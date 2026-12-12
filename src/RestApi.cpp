// Copyright (c) 2026 aMule Team
// SPDX-License-Identifier: GPL-2.0-or-later
//
// Embedded REST API server. Socket I/O runs on the daemon's existing Asio service threads; anything
// that reads or changes daemon state runs on the main thread, reached through
// wxTheApp->CallAfter() and answered back on the connection's strand. GET bodies are cached for a
// short TTL, so the cost of polling does not depend on the number of pollers. The one expensive
// operation, the SRP password check of /login, runs on a short-lived dedicated thread.

#include "config.h"

#define BOOST_ALL_NO_LIB

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cctype>
#include <cstdio>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <thread>
#include <vector>

#include <zlib.h>
#ifndef _WIN32
#include <fcntl.h>
#include <limits.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

#include "WarningsPush_Asio.h"
#include <boost/asio.hpp>
#include <boost/asio/steady_timer.hpp>
#include <boost/beast/core.hpp>
#include <boost/beast/http.hpp>
#include "WarningsPop.h"

#include <wx/app.h>
#include <wx/string.h>

#include "RestApi.h"
#include "RestApiHandlers.h"
#include "RestJson.h"
#include "UploadStatsJob.h"
#include "AsioContextAccess.h"
#include "Logger.h"
#include "Preferences.h"
#include "WebUiAssets.h"
#include <common/Format.h>
#include <common/MD5Sum.h>
#include <common/RateLimiter.h>
#include "libs/ec/cpp/ECCrypt.h"
#include "libs/ec/cpp/ECSRP.h"

namespace
{
namespace net = boost::asio;
namespace beast = boost::beast;
namespace http = beast::http;
using tcp = net::ip::tcp;
using Clock = std::chrono::steady_clock;

constexpr std::size_t kMaxHeaderBytes = 8 * 1024;
constexpr std::uint64_t kMaxBodyBytes = 16 * 1024;
constexpr std::size_t kMaxResponseBytes = 64 * 1024; // Bounds what one connection can queue to write
constexpr std::size_t kMaxQueryBytes = 255;
constexpr std::chrono::seconds kIoTimeout(10);     // Per read (whole request) and per write
constexpr std::chrono::seconds kHandoffTimeout(5); // Main-thread answer, so a busy loop is bounded
constexpr unsigned kMaxRequestsPerConnection = 100;
constexpr unsigned kMaxConnections = 16; // a browser opens up to about 6 at once
constexpr std::size_t kMaxAssetBytes = 256 * 1024;
constexpr std::size_t kMaxTokens = 8;
constexpr unsigned kTokenTtlSeconds = 3600;
constexpr std::size_t kTokenHexLength = 64;
constexpr std::chrono::milliseconds kCacheTtl(1000);
constexpr unsigned kLoginFailuresPerWindow = 5;
constexpr unsigned kLoginWindowSeconds = 60;
constexpr unsigned kLoginLockoutSeconds = 60;
constexpr std::chrono::seconds kStopWait(3);

std::string ErrorBody(std::string_view message)
{
	RestJson::Writer w;
	w.BeginObject();
	w.Field("error", message);
	w.EndObject();
	return w.Take();
}

std::uint64_t Fnv1a(const std::string &data)
{
	std::uint64_t hash = 14695981039346656037ull;
	for (const unsigned char c : data) {
		hash = (hash ^ c) * 1099511628211ull;
	}
	return hash;
}

std::string ETagFor(const std::string &body)
{
	char buf[24];
	std::snprintf(buf, sizeof(buf), "\"%016llx\"", static_cast<unsigned long long>(Fnv1a(body)));
	return buf;
}

// True when the If-None-Match list names the tag, or is "*".
bool ETagMatches(std::string_view header, const std::string &etag)
{
	if (header.empty()) {
		return false;
	}
	if (header == "*") {
		return true;
	}
	std::size_t pos = 0;
	while ((pos = header.find(etag, pos)) != std::string_view::npos) {
		const bool startOk = pos == 0 || header[pos - 1] == ' ' || header[pos - 1] == ',';
		const std::size_t end = pos + etag.size();
		const bool endOk = end == header.size() || header[end] == ' ' || header[end] == ',';
		if (startOk && endOk) {
			return true;
		}
		++pos;
	}
	return false;
}

std::vector<std::string_view> Segments(std::string_view path);

// Headers of every static response, errors included.
const std::pair<const char *, const char *> kStaticSecurityHeaders[] = {
	{ "Content-Security-Policy",
		"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
		"connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" },
	{ "Referrer-Policy", "no-referrer" },
	{ "Cross-Origin-Opener-Policy", "same-origin" },
	{ "X-Frame-Options", "DENY" },
	{ "Permissions-Policy", "interest-cohort=()" },
};

// Exact names only: every path segment is [A-Za-z0-9._-]+ and there is no "..". Anything else,
// such as '%', a backslash, NUL or a non-ASCII byte, is simply not an asset name.
bool ValidAssetName(std::string_view rel)
{
	if (rel.empty() || rel.size() > 200 || rel.find("..") != std::string_view::npos) {
		return false;
	}
	for (const auto segment : Segments(rel)) {
		if (segment.empty() || segment == ".") {
			return false;
		}
		for (const char c : segment) {
			const bool ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
					(c >= '0' && c <= '9') || c == '.' || c == '_' || c == '-';
			if (!ok) {
				return false;
			}
		}
	}
	return true;
}

// True when Accept-Encoding allows gzip: listed with a non-zero q, or covered by "*".
bool AcceptsGzip(std::string_view header)
{
	double gzipQ = -1;
	double starQ = -1;
	std::size_t pos = 0;
	while (pos <= header.size()) {
		std::size_t end = header.find(',', pos);
		if (end == std::string_view::npos) {
			end = header.size();
		}
		std::string item(header.substr(pos, end - pos));
		pos = end + 1;
		std::string name = item.substr(0, item.find(';'));
		std::string params =
			item.find(';') == std::string::npos ? std::string() : item.substr(item.find(';'));
		auto trim = [](std::string &t) {
			while (!t.empty() && (t.back() == ' ' || t.back() == '\t')) {
				t.pop_back();
			}
			std::size_t i = 0;
			while (i < t.size() && (t[i] == ' ' || t[i] == '\t')) {
				++i;
			}
			t.erase(0, i);
		};
		trim(name);
		for (char &c : name) {
			c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
		}
		double q = 1;
		const auto qpos = params.find("q=");
		if (qpos != std::string::npos) {
			q = std::strtod(params.c_str() + qpos + 2, nullptr);
		}
		if (name == "gzip" || name == "x-gzip") {
			gzipQ = q;
		} else if (name == "*") {
			starQ = q;
		}
	}
	return gzipQ >= 0 ? gzipQ > 0 : starQ > 0;
}

const WebUi::Asset *FindAsset(std::string_view rel)
{
	for (unsigned i = 0; i < WebUi::kAssetCount; ++i) {
		if (rel == WebUi::kAssets[i].path) {
			return &WebUi::kAssets[i];
		}
	}
	return nullptr;
}

// Inflates one embedded asset for a client that does not accept gzip. The buffer lives for
// one response only and is bounded by the build-time size limit.
bool InflateAsset(const WebUi::Asset &asset, std::string &out)
{
	out.assign(asset.size, '\0');
	z_stream zs{};
	if (inflateInit2(&zs, 15 + 16) != Z_OK) {
		return false;
	}
	zs.next_in = const_cast<Bytef *>(asset.gzip);
	zs.avail_in = asset.gzipSize;
	zs.next_out = reinterpret_cast<Bytef *>(out.data());
	zs.avail_out = asset.size;
	const int rc = inflate(&zs, Z_FINISH);
	const bool ok = rc == Z_STREAM_END && zs.avail_out == 0;
	inflateEnd(&zs);
	return ok;
}

// Development override (RestApiWebRoot). Only regular files that really live below the root
// are read, so a symlink leading outside it is refused. Not supported on Windows.
std::string DevMimeFor(std::string_view rel)
{
	const auto dot = rel.rfind('.');
	const std::string ext(dot == std::string_view::npos ? std::string_view() : rel.substr(dot + 1));
	static const std::map<std::string, std::string> types = {
		{ "html", "text/html; charset=utf-8" },
		{ "js", "text/javascript; charset=utf-8" },
		{ "css", "text/css; charset=utf-8" },
		{ "json", "application/json" },
		{ "svg", "image/svg+xml" },
		{ "png", "image/png" },
		{ "ico", "image/x-icon" },
		{ "txt", "text/plain; charset=utf-8" },
		{ "woff2", "font/woff2" },
	};
	const auto it = types.find(ext);
	return it == types.end() ? "application/octet-stream" : it->second;
}

bool ResolveWebRoot(const std::string &configured, std::string &resolved)
{
#ifdef _WIN32
	(void)configured;
	(void)resolved;
	return false;
#else
	char buf[PATH_MAX];
	struct stat sb;
	if (!::realpath(configured.c_str(), buf) || ::stat(buf, &sb) != 0 || !S_ISDIR(sb.st_mode) ||
		std::string(buf) == "/") {
		return false;
	}
	resolved = buf;
	return true;
#endif
}

bool ReadDevFile(const std::string &root, std::string_view rel, std::string &out)
{
#ifdef _WIN32
	(void)root;
	(void)rel;
	(void)out;
	return false;
#else
	const std::string joined = root + "/" + std::string(rel);
	char buf[PATH_MAX];
	if (!::realpath(joined.c_str(), buf)) {
		return false;
	}
	const std::string real(buf);
	if (real.size() <= root.size() + 1 || real.compare(0, root.size(), root) != 0 ||
		real[root.size()] != '/') {
		return false;
	}
	struct stat sb;
	if (::stat(real.c_str(), &sb) != 0 || !S_ISREG(sb.st_mode) ||
		static_cast<std::uint64_t>(sb.st_size) > kMaxAssetBytes) {
		return false;
	}
#ifdef O_CLOEXEC
	const int fd = ::open(real.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
#else
	const int fd = ::open(real.c_str(), O_RDONLY | O_NONBLOCK); // the QNAP sysroot is old
#endif
	if (fd < 0) {
		return false;
	}
	out.clear();
	char chunk[8192];
	ssize_t n;
	while ((n = ::read(fd, chunk, sizeof(chunk))) > 0) {
		out.append(chunk, static_cast<std::size_t>(n));
		if (out.size() > kMaxAssetBytes) {
			break;
		}
	}
	::close(fd);
	return n == 0 && out.size() <= kMaxAssetBytes;
#endif
}

std::string Base64Decode(std::string_view in)
{
	std::string out;
	std::uint32_t acc = 0;
	int bits = 0;
	for (const char c : in) {
		int v;
		if (c >= 'A' && c <= 'Z') {
			v = c - 'A';
		} else if (c >= 'a' && c <= 'z') {
			v = c - 'a' + 26;
		} else if (c >= '0' && c <= '9') {
			v = c - '0' + 52;
		} else if (c == '+') {
			v = 62;
		} else if (c == '/') {
			v = 63;
		} else if (c == '=') {
			break;
		} else {
			return std::string();
		}
		acc = (acc << 6) | static_cast<std::uint32_t>(v);
		bits += 6;
		if (bits >= 8) {
			bits -= 8;
			out.push_back(static_cast<char>((acc >> bits) & 0xff));
		}
	}
	return out;
}

void Wipe(std::string &s)
{
	ECCrypt::SecureWipe(reinterpret_cast<std::uint8_t *>(s.data()), s.size());
	s.clear();
}

// Digest the EC clients derive from the password, see ExternalConnector.
std::string PasswordDigest(const std::string &password)
{
	return std::string(MD5Sum(wxString::FromUTF8(password.data(), password.size())).GetHash().utf8_str());
}

// Small in-memory table of bearer tokens. Thread-safe: logins add from the verification thread's
// result handler, every request reads from an Asio thread. A token is only valid under the EC
// password generation it was issued for, so changing the password revokes every token at once.
class TokenTable
{
public:
	~TokenTable() { Wipe(); }

	// Returns the new 64-hex-digit token, or an empty string if no randomness is available.
	std::string Issue(std::uint32_t generation)
	{
		std::vector<std::uint8_t> raw;
		try {
			raw = ECCrypt::RandomBytes(kTokenHexLength / 2);
		} catch (const std::exception &) {
			return std::string();
		}
		if (raw.size() != kTokenHexLength / 2) {
			return std::string();
		}
		std::string token;
		static const char digits[] = "0123456789abcdef";
		for (const auto b : raw) {
			token.push_back(digits[b >> 4]);
			token.push_back(digits[b & 15]);
		}
		ECCrypt::SecureWipe(raw);

		std::lock_guard<std::mutex> lock(m_mutex);
		const auto now = Clock::now();
		Entry *slot = nullptr;
		for (auto &e : m_entries) {
			if (e.used && e.expires <= now) {
				Clear(e);
			}
			if (!e.used && !slot) {
				slot = &e;
			}
		}
		if (!slot) {
			slot = &*std::min_element(m_entries.begin(),
				m_entries.end(),
				[](const Entry &a, const Entry &b) { return a.expires < b.expires; });
			Clear(*slot);
		}
		slot->used = true;
		std::copy(token.begin(), token.end(), slot->token.begin());
		slot->expires = now + std::chrono::seconds(kTokenTtlSeconds);
		slot->generation = generation;
		return token;
	}

	// Compares against every entry, without an early exit, so timing does not reveal which
	// token matched. Entries from an older password generation are dropped.
	bool Validate(std::string_view presented, std::uint32_t currentGeneration)
	{
		if (presented.size() != kTokenHexLength) {
			return false;
		}
		std::lock_guard<std::mutex> lock(m_mutex);
		const auto now = Clock::now();
		bool match = false;
		for (auto &e : m_entries) {
			if (e.used && e.generation != currentGeneration) {
				Clear(e);
			}
			unsigned diff = 0;
			for (std::size_t i = 0; i < kTokenHexLength; ++i) {
				diff |= static_cast<unsigned char>(e.token[i] ^ presented[i]);
			}
			if (e.used && e.expires > now && diff == 0) {
				match = true;
			}
		}
		return match;
	}

	void Wipe()
	{
		std::lock_guard<std::mutex> lock(m_mutex);
		for (auto &e : m_entries) {
			Clear(e);
		}
	}

private:
	struct Entry
	{
		bool used = false;
		std::array<char, kTokenHexLength> token{};
		Clock::time_point expires{};
		std::uint32_t generation = 0;
	};

	static void Clear(Entry &e)
	{
		e.used = false;
		ECCrypt::SecureWipe(reinterpret_cast<std::uint8_t *>(e.token.data()), e.token.size());
		e.expires = Clock::time_point{};
	}

	std::mutex m_mutex;
	std::array<Entry, kMaxTokens> m_entries;
};

struct Rendered
{
	unsigned status = 200;
	std::string body;
	std::string etag; // only for cacheable 200 responses
};

using Handler = RestApi::Response (*)(const RestApi::Request &);

// Route table. Adding an endpoint is one row plus its handler in RestApiHandlers.cpp.
// A "*" segment captures one path segment. Handlers must stay bounded: never walk the
// shared-file or waiting-client lists.
enum class RouteKind
{
	Login,      // POST, verified off the Asio threads, no token required
	CachedGet,  // GET, rendered on the main thread, cached ~1 s, token required
	Command,    // POST/DELETE, run on the main thread, never cached, token required
	Direct,     // thread-safe handler on Asio, larger responses allowed
	UploadStats // waits for a sliced calculation without blocking the main or Asio threads
};

struct Route
{
	std::string_view pattern;
	http::verb verb;
	RouteKind kind;
	Handler handler;
};

constexpr Route kRoutes[] = {
	{ "/login", http::verb::post, RouteKind::Login, nullptr },
	{ "/stats", http::verb::get, RouteKind::CachedGet, &RestApi::Stats },
	{ "/downloads", http::verb::get, RouteKind::CachedGet, &RestApi::DownloadsList },
	{ "/downloads", http::verb::post, RouteKind::Command, &RestApi::DownloadAdd },
	{ "/downloads/*/pause", http::verb::post, RouteKind::Command, &RestApi::DownloadPause },
	{ "/downloads/*/resume", http::verb::post, RouteKind::Command, &RestApi::DownloadResume },
	{ "/downloads/*/cancel", http::verb::post, RouteKind::Command, &RestApi::DownloadCancel },
	{ "/uploads", http::verb::get, RouteKind::CachedGet, &RestApi::UploadsList },
	{ "/search", http::verb::get, RouteKind::CachedGet, &RestApi::SearchGet },
	{ "/search", http::verb::post, RouteKind::Command, &RestApi::SearchStart },
	{ "/search", http::verb::delete_, RouteKind::Command, &RestApi::SearchStop },
	{ "/upload-stats", http::verb::get, RouteKind::Direct, &RestApi::UploadStatsGet },
	{ "/upload-stats", http::verb::post, RouteKind::UploadStats, nullptr },
};
constexpr std::size_t kRouteCount = sizeof(kRoutes) / sizeof(kRoutes[0]);

std::vector<std::string_view> Segments(std::string_view path)
{
	std::vector<std::string_view> out;
	std::size_t pos = 0;
	while (pos <= path.size()) {
		std::size_t end = path.find('/', pos);
		if (end == std::string_view::npos) {
			end = path.size();
		}
		out.push_back(path.substr(pos, end - pos));
		pos = end + 1;
	}
	return out;
}

bool MatchPattern(std::string_view pattern, std::string_view path, std::string &param)
{
	const auto want = Segments(pattern);
	const auto have = Segments(path);
	if (want.size() != have.size()) {
		return false;
	}
	for (std::size_t i = 0; i < want.size(); ++i) {
		if (want[i] == "*") {
			if (have[i].empty() || have[i].size() > 64) {
				return false;
			}
			param.assign(have[i]);
		} else if (want[i] != have[i]) {
			return false;
		}
	}
	return true;
}

using RenderCallback = std::function<void(std::shared_ptr<const Rendered>)>;

struct Waiter
{
	std::string key;
	RestApi::Request request;
	RenderCallback callback;
};

// One cached body per route (for the last query string seen), with a single drain in flight on
// the main thread; requests arriving meanwhile queue up and are answered from the same drain.
class CachedEndpoint
{
public:
	std::shared_ptr<const Rendered> Fresh(const std::string &key)
	{
		std::lock_guard<std::mutex> lock(m_mutex);
		if (m_value && key == m_key && Clock::now() - m_built < kCacheTtl) {
			return m_value;
		}
		return nullptr;
	}

	enum class Join
	{
		StartDrain,
		Queued,
		Full
	};

	Join AddWaiter(Waiter waiter)
	{
		std::lock_guard<std::mutex> lock(m_mutex);
		if (m_waiters.size() >= kMaxConnections) {
			return Join::Full;
		}
		m_waiters.push_back(std::move(waiter));
		if (m_draining) {
			return Join::Queued;
		}
		m_draining = true;
		return Join::StartDrain;
	}

	// Moves the queued waiters out. Returns false, and ends the drain, when there are none.
	bool TakeWaiters(std::vector<Waiter> &out)
	{
		std::lock_guard<std::mutex> lock(m_mutex);
		if (m_waiters.empty()) {
			m_draining = false;
			return false;
		}
		out.swap(m_waiters);
		return true;
	}

	void Store(const std::string &key, std::shared_ptr<const Rendered> value)
	{
		std::lock_guard<std::mutex> lock(m_mutex);
		m_value = std::move(value);
		m_key = key;
		m_built = Clock::now();
	}

	void Invalidate()
	{
		std::lock_guard<std::mutex> lock(m_mutex);
		m_value.reset();
	}

private:
	std::mutex m_mutex;
	std::shared_ptr<const Rendered> m_value;
	std::string m_key;
	Clock::time_point m_built;
	std::vector<Waiter> m_waiters;
	bool m_draining = false;
};

class Session;

struct State
{
	State()
	: limiter(CRateLimiter::Config{ kLoginWindowSeconds, kLoginFailuresPerWindow, kLoginLockoutSeconds })
	{
	}

	std::string webRoot; // resolved development override directory; empty = embedded assets
	std::atomic<bool> stopped{ false };
	std::atomic<bool> verifying{ false };
	std::atomic<unsigned> activeSessions{ 0 };
	TokenTable tokens;
	CRateLimiter limiter;
	std::array<CachedEndpoint, kRouteCount> cache;

	std::mutex sessionsMutex;
	std::condition_variable sessionsGone;
	std::map<Session *, std::weak_ptr<Session>> sessions;

	std::unique_ptr<tcp::acceptor> acceptor;
	std::unique_ptr<net::steady_timer> retryTimer;

	// The verification thread. At most one is running: `verifying` is held for its whole life.
	std::mutex workerMutex;
	std::thread worker;

	void StartWorker(std::function<void()> fn)
	{
		std::lock_guard<std::mutex> lock(workerMutex);
		if (worker.joinable()) {
			worker.join(); // already finished: it released `verifying` before we got here
		}
		worker = std::thread(std::move(fn));
	}

	// Releases the finished thread's resources unless a new verification has started.
	void ReapWorkerIfIdle()
	{
		std::lock_guard<std::mutex> lock(workerMutex);
		if (worker.joinable() && !verifying.load()) {
			worker.join();
		}
	}

	void JoinWorker()
	{
		std::lock_guard<std::mutex> lock(workerMutex);
		if (worker.joinable()) {
			worker.join();
		}
	}

	void InvalidateCaches()
	{
		for (auto &endpoint : cache) {
			endpoint.Invalidate();
		}
	}
};

std::shared_ptr<const Rendered> Render(Handler handler, const RestApi::Request &request)
{
	auto out = std::make_shared<Rendered>();
	try {
		RestApi::Response r = handler(request);
		out->status = r.status;
		out->body = std::move(r.body);
		if (out->status == 200) {
			out->etag = ETagFor(out->body);
		}
	} catch (const std::exception &) {
		out->status = 500;
		out->body = ErrorBody("internal error");
		out->etag.clear();
	}
	return out;
}

// Main thread: answers every queued waiter of one GET route, building each distinct body once.
void DrainEndpoint(const std::shared_ptr<State> &st, std::size_t index, Handler handler)
{
	CachedEndpoint &endpoint = st->cache[index];
	std::vector<Waiter> batch;
	while (endpoint.TakeWaiters(batch)) {
		for (auto &w : batch) {
			std::shared_ptr<const Rendered> result;
			if (!st->stopped) {
				result = endpoint.Fresh(w.key);
				if (!result) {
					result = Render(handler, w.request);
					if (result->status == 200) {
						endpoint.Store(w.key, result);
					}
				}
			}
			w.callback(result);
		}
		batch.clear();
	}
}

// Main thread: runs one mutating command. Cached bodies are dropped so the next read is fresh.
void RunCommand(const std::shared_ptr<State> &st,
	Handler handler,
	const RestApi::Request &request,
	const RenderCallback &callback)
{
	if (st->stopped) {
		callback(nullptr);
		return;
	}
	auto result = Render(handler, request);
	st->InvalidateCaches();
	callback(result);
}

class Session : public std::enable_shared_from_this<Session>
{
public:
	Session(tcp::socket socket, std::shared_ptr<State> st, std::string peerIp)
	: m_stream(std::move(socket))
	, m_exec(m_stream.get_executor())
	, m_timer(m_exec)
	, m_state(std::move(st))
	, m_peerIp(std::move(peerIp))
	{
		m_state->activeSessions.fetch_add(1);
	}

	~Session()
	{
		{
			std::lock_guard<std::mutex> lock(m_state->sessionsMutex);
			m_state->sessions.erase(this);
			m_state->activeSessions.fetch_sub(1);
		}
		m_state->sessionsGone.notify_all();
	}

	void Start()
	{
		net::dispatch(m_exec, [self = shared_from_this()] { self->Read(); });
	}

	void RequestClose()
	{
		net::post(m_exec, [self = shared_from_this()] { self->Close(); });
	}

private:
	using Headers = std::vector<std::pair<std::string, std::string>>;

	void Close()
	{
		beast::error_code ec;
		m_closed = true;
		m_timer.cancel();
		m_stream.socket().shutdown(tcp::socket::shutdown_both, ec);
		m_stream.close();
	}

	void Read()
	{
		if (m_closed || m_state->stopped) {
			return Close();
		}
		m_head = false;
		m_parser.emplace();
		m_parser->header_limit(static_cast<std::uint32_t>(kMaxHeaderBytes));
		m_parser->body_limit(kMaxBodyBytes);
		m_stream.expires_after(kIoTimeout);
		http::async_read(m_stream,
			m_buffer,
			*m_parser,
			[self = shared_from_this()](beast::error_code ec, std::size_t) { self->OnRead(ec); });
	}

	void OnRead(beast::error_code ec)
	{
		if (ec == http::error::header_limit) {
			return Reply(431, ErrorBody("request header too large"), false);
		}
		if (ec == http::error::body_limit) {
			return Reply(413, ErrorBody("request body too large"), false);
		}
		if (ec == http::error::end_of_stream || ec == net::error::operation_aborted ||
			ec == beast::error::timeout || ec == net::error::connection_reset) {
			return Close();
		}
		if (ec) {
			return Reply(400, ErrorBody("bad request"), false);
		}
		++m_requests;
		Dispatch(m_parser->get());
	}

	void Dispatch(const http::request<http::string_body> &req)
	{
		m_keepAlive = req.keep_alive() && m_requests < kMaxRequestsPerConnection;
		const std::string_view target(req.target().data(), req.target().size());
		const std::size_t qmark = target.find('?');
		const std::string_view path = target.substr(0, qmark);
		const std::string_view query =
			qmark == std::string_view::npos ? std::string_view() : target.substr(qmark + 1);
		m_head = req.method() == http::verb::head;

		if (path == "/" || path == "/index.html" || path.substr(0, 4) == "/ui/") {
			return HandleStatic(req, path);
		}

		const Route *route = nullptr;
		std::string param;
		std::string allow;
		for (const auto &r : kRoutes) {
			std::string candidate;
			if (!MatchPattern(r.pattern, path, candidate)) {
				continue;
			}
			if (r.verb == req.method()) {
				route = &r;
				param = std::move(candidate);
				break;
			}
			const std::string verb(http::to_string(r.verb));
			if (allow.find(verb) == std::string::npos) {
				allow += allow.empty() ? verb : ", " + verb;
			}
		}
		if (!route) {
			if (!allow.empty()) {
				return Reply(405,
					ErrorBody("method not allowed"),
					m_keepAlive,
					{ { "Allow", allow } });
			}
			return Reply(404, ErrorBody("not found"), m_keepAlive);
		}
		if (query.size() > kMaxQueryBytes) {
			return Reply(400, ErrorBody("query string too long"), m_keepAlive);
		}

		if (route->kind == RouteKind::Login) {
			return HandleLogin(req);
		}

		const std::string_view auth(
			req[http::field::authorization].data(), req[http::field::authorization].size());
		const std::string_view prefix = "Bearer ";
		if (auth.substr(0, prefix.size()) != prefix ||
			!m_state->tokens.Validate(
				auth.substr(prefix.size()), thePrefs::ECPasswordGeneration())) {
			return Reply(401,
				ErrorBody("unauthorized"),
				m_keepAlive,
				{ { "WWW-Authenticate", "Bearer" } });
		}

		RestApi::Request request{ std::move(param), std::string(query), std::string() };
		const std::string_view inm(
			req[http::field::if_none_match].data(), req[http::field::if_none_match].size());
		m_ifNoneMatch.assign(inm.data(), inm.size());
		if (route->kind == RouteKind::CachedGet) {
			HandleCached(static_cast<std::size_t>(route - kRoutes), *route, std::move(request));
		} else if (route->kind == RouteKind::Direct) {
			request.body = req.body();
			const RestApi::Response r = route->handler(request);
			Reply(r.status,
				r.body,
				m_keepAlive,
				{},
				"application/json",
				UploadStats::kMaxResultBytes);
		} else if (route->kind == RouteKind::UploadStats) {
			request.body = req.body();
			HandleUploadStats(std::move(request));
		} else {
			request.body = req.body();
			HandleCommand(*route, std::move(request));
		}
	}

	RenderCallback MakeCallback(std::uint64_t seq)
	{
		return [self = shared_from_this(), seq](std::shared_ptr<const Rendered> value) {
			net::post(self->m_exec, [self, seq, value] { self->OnRendered(seq, value); });
		};
	}

	void HandleCached(std::size_t index, const Route &route, RestApi::Request request)
	{
		const std::string key = request.query;
		if (auto fresh = m_state->cache[index].Fresh(key)) {
			return ReplyRendered(*fresh);
		}
		const std::uint64_t seq = ++m_sequence;
		auto join =
			m_state->cache[index].AddWaiter(Waiter{ key, std::move(request), MakeCallback(seq) });
		if (join == CachedEndpoint::Join::Full) {
			return Reply(503, ErrorBody("busy"), m_keepAlive, { { "Retry-After", "1" } });
		}
		ArmHandoffTimer(seq, 503, "busy");
		if (join == CachedEndpoint::Join::StartDrain) {
			wxTheApp->CallAfter([st = m_state, index, handler = route.handler] {
				DrainEndpoint(st, index, handler);
			});
		}
	}

	void HandleCommand(const Route &route, RestApi::Request request)
	{
		const std::uint64_t seq = ++m_sequence;
		ArmHandoffTimer(
			seq, 504, "timed out waiting for the daemon; the command may still be applied");
		wxTheApp->CallAfter([st = m_state,
					    handler = route.handler,
					    request = std::move(request),
					    callback = MakeCallback(seq)] {
			RunCommand(st, handler, request, callback);
		});
	}

	void HandleUploadStats(RestApi::Request request)
	{
		if (!request.body.empty() || !request.query.empty()) {
			return Reply(400, ErrorBody("this command takes no parameters"), m_keepAlive);
		}
		const std::uint64_t seq = ++m_sequence;
		ArmHandoffTimer(seq, 504, "upload stats calculation timed out", std::chrono::seconds(310));
		wxTheApp->CallAfter([st = m_state, callback = MakeCallback(seq)] {
			if (st->stopped) {
				callback(nullptr);
				return;
			}
			auto reply = [callback](unsigned status, const char *message) {
				auto result = std::make_shared<Rendered>();
				result->status = status;
				if (message) {
					result->body = ErrorBody(message);
				}
				callback(result);
			};
			bool alreadyRunning = false;
			if (!UploadStats::Start(alreadyRunning, [reply](const std::string &outcome) {
				    if (outcome.empty()) {
					    reply(204, nullptr);
				    } else if (outcome == "timeout") {
					    reply(504, "upload stats calculation timed out");
				    } else {
					    reply(500, "upload stats calculation failed");
				    }
			    })) {
				reply(alreadyRunning ? 409 : 500,
					alreadyRunning ? "an upload stats calculation is already running"
						       : "cannot start the upload stats calculation");
			}
		});
	}

	void OnRendered(std::uint64_t seq, const std::shared_ptr<const Rendered> &value)
	{
		if (seq != m_sequence || m_closed) {
			return;
		}
		m_timer.cancel();
		++m_sequence;
		if (!value) {
			return Reply(503, ErrorBody("unavailable"), m_keepAlive, { { "Retry-After", "1" } });
		}
		ReplyRendered(*value);
	}

	void ReplyRendered(const Rendered &r)
	{
		Headers headers;
		if (!r.etag.empty()) {
			if (ETagMatches(m_ifNoneMatch, r.etag)) {
				return Reply(304, std::string(), m_keepAlive, { { "ETag", r.etag } });
			}
			headers.emplace_back("ETag", r.etag);
		}
		Reply(r.status, r.body, m_keepAlive, headers);
	}

	// Bounds how long a request may wait for the main thread. A reply that arrives later is
	// ignored because the sequence number has moved on.
	void ArmHandoffTimer(std::uint64_t seq,
		unsigned status,
		std::string message,
		std::chrono::seconds timeout = kHandoffTimeout)
	{
		m_timer.expires_after(timeout);
		m_timer.async_wait([self = shared_from_this(), seq, status, message = std::move(message)](
					   beast::error_code ec) {
			if (ec || seq != self->m_sequence || self->m_closed) {
				return;
			}
			++self->m_sequence;
			if (self->m_loginPending) {
				self->m_loginPending = false;
				self->m_state->verifying = false;
				Wipe(self->m_password);
			}
			Headers headers;
			if (status == 503) {
				headers.emplace_back("Retry-After", "1");
			}
			self->Reply(status, ErrorBody(message), self->m_keepAlive, headers);
		});
	}

	// Static web UI: no token, no main thread, no login limiter. Only exact asset names match.
	void HandleStatic(const http::request<http::string_body> &req, std::string_view path)
	{
		Headers headers;
		for (const auto &h : kStaticSecurityHeaders) {
			headers.emplace_back(h.first, h.second);
		}
		if (req.method() != http::verb::get && req.method() != http::verb::head) {
			headers.emplace_back("Allow", "GET, HEAD");
			return Reply(405, ErrorBody("method not allowed"), m_keepAlive, headers);
		}
		std::string_view rel = "index.html";
		if (path.substr(0, 4) == "/ui/") {
			rel = path.substr(4);
			if (rel == "index.html") {
				rel = std::string_view(); // only served at / and /index.html
			}
		}
		if (!ValidAssetName(rel)) {
			return Reply(404, ErrorBody("not found"), m_keepAlive, headers);
		}
		const std::string_view inm(
			req[http::field::if_none_match].data(), req[http::field::if_none_match].size());
		headers.emplace_back("Cache-Control", "no-cache");

		std::string body;
		std::string etag;
		std::string mime;
		// Flags always come from the exact embedded inventory, including in development mode.
		if (m_state->webRoot.empty() || rel.substr(0, 6) == "flags/") {
			const WebUi::Asset *asset = FindAsset(rel);
			if (!asset) {
				return Reply(404, ErrorBody("not found"), m_keepAlive, headers);
			}
			// One strong ETag per representation: the gzip bytes differ from the identity ones.
			const bool gzip =
				AcceptsGzip(std::string_view(req[http::field::accept_encoding].data(),
					req[http::field::accept_encoding].size()));
			etag = asset->etag;
			if (gzip) {
				etag.insert(etag.size() - 1, "-gzip");
			}
			mime = asset->mime;
			headers.emplace_back("Vary", "Accept-Encoding");
			headers.emplace_back("ETag", etag);
			if (ETagMatches(inm, etag)) {
				return Reply(304, std::string(), m_keepAlive, headers);
			}
			if (gzip) {
				headers.emplace_back("Content-Encoding", "gzip");
				body.assign(reinterpret_cast<const char *>(asset->gzip), asset->gzipSize);
			} else if (!InflateAsset(*asset, body)) {
				return Reply(500, ErrorBody("internal error"), m_keepAlive, headers);
			}
		} else {
			if (!ReadDevFile(m_state->webRoot, rel, body)) {
				return Reply(404, ErrorBody("not found"), m_keepAlive, headers);
			}
			etag = ETagFor(body);
			mime = DevMimeFor(rel);
			headers.emplace_back("ETag", etag);
			if (ETagMatches(inm, etag)) {
				return Reply(304, std::string(), m_keepAlive, headers);
			}
		}
		Reply(200, std::move(body), m_keepAlive, headers, mime.c_str(), kMaxAssetBytes);
	}

	// The password comes from an HTTP Basic header (primary) or a JSON body {"password": "..."}.
	// A JSON body may instead carry {"password_md5": "<32 hex>"}: the digest EC clients and
	// their configuration files already hold, checked exactly like the digest of a password.
	bool ExtractPassword(
		const http::request<http::string_body> &req, std::string &password, bool &isDigest)
	{
		const std::string_view auth(
			req[http::field::authorization].data(), req[http::field::authorization].size());
		const std::string_view basic = "Basic ";
		if (auth.substr(0, basic.size()) == basic) {
			std::string decoded = Base64Decode(auth.substr(basic.size()));
			const auto colon = decoded.find(':');
			if (colon == std::string::npos) {
				Wipe(decoded);
				return false;
			}
			password = decoded.substr(colon + 1);
			Wipe(decoded);
			return true;
		}
		std::vector<RestJson::Field> fields;
		if (!RestJson::FlatObjectReader(req.body()).Read(fields)) {
			return false;
		}
		for (auto &f : fields) {
			if ((f.key == "password" || f.key == "password_md5") &&
				f.type == RestJson::Field::String) {
				isDigest = f.key == "password_md5";
				password = std::move(f.text);
				Wipe(f.text);
				return true;
			}
		}
		return false;
	}

	void HandleLogin(const http::request<http::string_body> &req)
	{
		const Headers noStore{ { "Cache-Control", "no-store" } };
		std::string password;
		bool isDigest = false;
		if (!ExtractPassword(req, password, isDigest)) {
			return Reply(400, ErrorBody("credentials required"), m_keepAlive, noStore);
		}
		const auto decision = m_state->limiter.Check(m_peerIp);
		if (decision.locked_out) {
			Wipe(password);
			return Reply(429,
				ErrorBody("too many failed attempts"),
				m_keepAlive,
				{ { "Retry-After", std::to_string(decision.retry_after_seconds) },
					{ "Cache-Control", "no-store" } });
		}
		// One expensive verification at a time, daemon-wide.
		if (m_state->verifying.exchange(true)) {
			Wipe(password);
			return Reply(503,
				ErrorBody("busy"),
				m_keepAlive,
				{ { "Retry-After", "1" }, { "Cache-Control", "no-store" } });
		}
		m_loginPending = true;
		m_password = std::move(password);
		m_passwordIsDigest = isDigest;
		const std::uint64_t seq = ++m_sequence;
		ArmHandoffTimer(seq, 503, "busy");
		// The verifier and its generation are read together on the main thread.
		wxTheApp->CallAfter([self = shared_from_this(), seq] {
			std::string verifier(thePrefs::ECPasswordVerifier().utf8_str());
			const std::uint32_t generation = thePrefs::ECPasswordGeneration();
			net::post(self->m_exec,
				[self, seq, verifier = std::move(verifier), generation]() mutable {
					self->StartVerify(seq, std::move(verifier), generation);
				});
		});
	}

	// On the strand: hands the expensive check to the dedicated thread.
	void StartVerify(std::uint64_t seq, std::string verifierText, std::uint32_t generation)
	{
		if (seq != m_sequence || !m_loginPending) {
			return; // timed out meanwhile; the timer released the slot
		}
		m_timer.cancel();
		m_loginPending = false;
		if (m_closed || m_state->stopped) {
			Wipe(m_password);
			m_state->verifying = false;
			return;
		}
		++m_sequence;
		const std::uint64_t resultSeq = m_sequence;
		m_state->StartWorker([st = m_state,
					     self = shared_from_this(),
					     ip = m_peerIp,
					     password = std::move(m_password),
					     isDigest = m_passwordIsDigest,
					     verifierText = std::move(verifierText),
					     generation,
					     resultSeq]() mutable {
			bool ok = false;
			if (!st->stopped && !verifierText.empty()) {
				try {
					std::string digest = isDigest ? password : PasswordDigest(password);
					if (isDigest) {
						for (char &c : digest) {
							c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
						}
					}
					if (ECSRP::IsPasswordDigest(digest)) {
						ok = ECSRP::Verifier::Decode(verifierText).Matches(digest);
					}
					Wipe(digest);
				} catch (const std::exception &) {
					ok = false;
				}
			}
			Wipe(password);
			if (ok) {
				st->limiter.NoteSuccess(ip);
			} else {
				st->limiter.NoteFailure(ip);
			}
			st->verifying = false;
			// The session is kept alive by this thread until the answer is posted: while the
			// check runs it has no operation pending, so nothing else would hold it.
			net::post(self->m_exec, [self, resultSeq, ok, generation] {
				self->OnVerified(resultSeq, ok, generation);
			});
		});
		m_password.clear();
	}

	void OnVerified(std::uint64_t seq, bool ok, std::uint32_t generation)
	{
		m_state->ReapWorkerIfIdle();
		if (seq != m_sequence || m_closed) {
			return;
		}
		++m_sequence;
		const Headers noStore{ { "Cache-Control", "no-store" } };
		if (!ok) {
			return Reply(401, ErrorBody("invalid credentials"), m_keepAlive, noStore);
		}
		const std::string token = m_state->tokens.Issue(generation);
		if (token.empty()) {
			return Reply(500, ErrorBody("internal error"), m_keepAlive, noStore);
		}
		RestJson::Writer w;
		w.BeginObject();
		w.Field("token", token);
		w.Field("expires_in", kTokenTtlSeconds);
		w.EndObject();
		Reply(200, w.Take(), m_keepAlive, noStore);
	}

	void Reply(unsigned status,
		std::string body,
		bool keepAlive,
		const Headers &extra = {},
		const char *contentType = "application/json",
		std::size_t maxBody = kMaxResponseBytes)
	{
		if (body.size() > maxBody) {
			status = 500;
			body = ErrorBody("response too large");
		}
		m_response = std::make_unique<http::response<http::string_body>>(
			static_cast<http::status>(status), 11);
		m_response->set(http::field::server, "amuled");
		for (const auto &h : extra) {
			m_response->set(h.first, h.second);
		}
		if (m_response->find("X-Content-Type-Options") == m_response->end()) {
			m_response->set("X-Content-Type-Options", "nosniff");
		}
		if (m_response->find(http::field::cache_control) == m_response->end()) {
			m_response->set(http::field::cache_control, "no-store");
		}
		m_response->keep_alive(keepAlive);
		if (status != 304 && status != 204 && !body.empty()) {
			m_response->set(http::field::content_type, contentType);
			m_response->body() = std::move(body);
		}
		m_response->prepare_payload();
		if (m_head) {
			m_response->body().clear(); // HEAD: the headers, Content-Length included, of the GET
		}
		m_stream.expires_after(kIoTimeout);
		http::async_write(m_stream,
			*m_response,
			[self = shared_from_this()](beast::error_code ec, std::size_t) {
				if (ec || !self->m_response->keep_alive()) {
					return self->Close();
				}
				self->m_response.reset();
				self->Read();
			});
	}

	beast::basic_stream<tcp, net::any_io_executor> m_stream;
	net::any_io_executor m_exec;
	net::steady_timer m_timer;
	std::shared_ptr<State> m_state;
	std::string m_peerIp;
	beast::flat_buffer m_buffer{ kMaxHeaderBytes + kMaxBodyBytes };
	std::optional<http::request_parser<http::string_body>> m_parser;
	std::unique_ptr<http::response<http::string_body>> m_response;
	std::string m_ifNoneMatch;
	std::string m_password;
	bool m_passwordIsDigest = false;
	std::uint64_t m_sequence = 0;
	unsigned m_requests = 0;
	bool m_keepAlive = false;
	bool m_head = false;
	bool m_loginPending = false;
	bool m_closed = false;
};

void Accept(const std::shared_ptr<State> &st);

void OnAccept(const std::shared_ptr<State> &st, beast::error_code ec, tcp::socket socket)
{
	if (st->stopped || ec == net::error::operation_aborted) {
		return;
	}
	if (ec) {
		// Transient failure such as running out of descriptors: back off, do not spin.
		st->retryTimer->expires_after(std::chrono::milliseconds(200));
		st->retryTimer->async_wait([st](beast::error_code wait) {
			if (!wait) {
				Accept(st);
			}
		});
		return;
	}
	if (st->activeSessions.load() >= kMaxConnections) {
		beast::error_code ignored;
		socket.close(ignored);
		return Accept(st);
	}
	std::string peer;
	beast::error_code ignored;
	const auto remote = socket.remote_endpoint(ignored);
	if (!ignored) {
		peer = remote.address().to_string();
	}
	auto session = std::make_shared<Session>(std::move(socket), st, peer);
	{
		std::lock_guard<std::mutex> lock(st->sessionsMutex);
		st->sessions[session.get()] = session;
	}
	session->Start();
	Accept(st);
}

void Accept(const std::shared_ptr<State> &st)
{
	if (st->stopped || !st->acceptor) {
		return;
	}
	st->acceptor->async_accept(net::make_strand(AsioNextContext()),
		[st](beast::error_code ec, tcp::socket socket) { OnAccept(st, ec, std::move(socket)); });
}

} // namespace

struct CRestApi::Impl
{
	std::shared_ptr<State> state;
};

CRestApi::CRestApi() = default;

CRestApi::~CRestApi()
{
	Stop();
}

bool CRestApi::Start(const wxString &address, unsigned port, const wxString &webRoot)
{
	if (m_impl) {
		return true;
	}
	if (thePrefs::ECPasswordVerifier().IsEmpty()) {
		AddLogLineC(_("REST API not started: the external connection (EC) password is empty. "
			      "Set a password first; the API never runs unauthenticated."));
		return false;
	}
	try {
		ECSRP::Verifier::Decode(std::string(thePrefs::ECPasswordVerifier().utf8_str()));
	} catch (const std::exception &) {
		AddLogLineC(_("REST API not started: the external connection password verifier is invalid."));
		return false;
	}
	if (port == 0 || port > 65535) {
		AddLogLineC(CFormat(_("REST API not started: invalid port %u.")) % port);
		return false;
	}
	beast::error_code ec;
	const std::string host =
		address.IsEmpty() ? std::string("127.0.0.1") : std::string(address.utf8_str());
	const auto ip = net::ip::make_address(host, ec);
	if (ec) {
		AddLogLineC(CFormat(_("REST API not started: '%s' is not a valid IP address.")) % address);
		return false;
	}

	auto st = std::make_shared<State>();
	if (!webRoot.IsEmpty()) {
		if (ResolveWebRoot(std::string(webRoot.utf8_str()), st->webRoot)) {
			AddLogLineC(
				CFormat(_(
					"WARNING: the REST API serves the web UI from the directory '%s' "
					"(RestApiWebRoot, for development) instead of the embedded files.")) %
				wxString::FromUTF8(st->webRoot.c_str()));
		} else {
			AddLogLineC(CFormat(_("RestApiWebRoot '%s' is not a usable directory; serving the "
					      "embedded web UI.")) %
				    webRoot);
		}
	}
	auto &io = AsioListenerContext();
	st->retryTimer = std::make_unique<net::steady_timer>(io);
	st->acceptor = std::make_unique<tcp::acceptor>(io);
	const tcp::endpoint endpoint(ip, static_cast<unsigned short>(port));
	st->acceptor->open(endpoint.protocol(), ec);
	if (!ec) {
		st->acceptor->set_option(net::socket_base::reuse_address(true), ec);
	}
	if (!ec) {
		st->acceptor->bind(endpoint, ec);
	}
	if (!ec) {
		st->acceptor->listen(16, ec);
	}
	if (ec) {
		AddLogLineC(CFormat(_("REST API not started: cannot listen on %s:%u (%s).")) % address %
			    port % wxString::FromUTF8(ec.message().c_str()));
		return false;
	}

	UploadStats::Init(std::string(thePrefs::GetConfigDir().utf8_str()));
	m_impl = std::make_shared<Impl>();
	m_impl->state = st;
	net::post(io, [st] { Accept(st); });
	AddLogLineN(CFormat(_("REST API listening on %s:%u.")) % wxString::FromUTF8(ip.to_string().c_str()) %
		    port);
	if (st->webRoot.empty()) {
		AddLogLineN(CFormat(_("REST API serves the embedded web UI (%u files, version %s).")) %
			    WebUi::kAssetCount % wxString::FromUTF8(WebUi::kVersion));
	}
	if (!ip.is_loopback()) {
		AddLogLineC(_("WARNING: the REST API is not bound to a loopback address and has no TLS; "
			      "credentials and tokens cross the network in clear text."));
	}
	return true;
}

void CRestApi::Stop()
{
	if (!m_impl) {
		return;
	}
	const auto st = m_impl->state;
	m_impl.reset();
	st->stopped = true;
	RestApi::ReleaseSearch();
	UploadStats::Shutdown();

	// The acceptor is only used from the listener context, so it is closed and released there.
	struct Done
	{
		std::mutex m;
		std::condition_variable cv;
		bool closed = false;
	};
	auto done = std::make_shared<Done>();
	net::post(AsioListenerContext(), [st, done] {
		beast::error_code ec;
		st->acceptor->close(ec);
		st->acceptor.reset();
		st->retryTimer.reset();
		std::lock_guard<std::mutex> lock(done->m);
		done->closed = true;
		done->cv.notify_all();
	});
	{
		std::unique_lock<std::mutex> lock(done->m);
		done->cv.wait_for(lock, kStopWait, [&] { return done->closed; });
	}

	std::vector<std::shared_ptr<Session>> live;
	{
		std::lock_guard<std::mutex> lock(st->sessionsMutex);
		for (auto &entry : st->sessions) {
			if (auto s = entry.second.lock()) {
				live.push_back(std::move(s));
			}
		}
	}
	for (auto &s : live) {
		s->RequestClose();
	}
	live.clear();
	{
		std::unique_lock<std::mutex> lock(st->sessionsMutex);
		st->sessionsGone.wait_for(lock, kStopWait, [&] { return st->sessions.empty(); });
	}
	// A password check in flight finishes first (it never blocks on anything we hold).
	st->JoinWorker();
	st->tokens.Wipe();
}

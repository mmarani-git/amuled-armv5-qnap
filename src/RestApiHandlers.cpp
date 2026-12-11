// Copyright (c) 2026 aMule Team
// SPDX-License-Identifier: GPL-2.0-or-later
//
// Handlers of the embedded REST API. They run on the main thread (see RestApi.cpp) and call the
// same core functions the EC handlers call. Cost rules, kept for every handler:
//  - nothing walks the shared files or the waiting-client list;
//  - output is capped, and each item uses O(1) getters only;
//  - every JSON string is escaped and valid UTF-8.

#include "config.h"

#include <algorithm>
#include <cstdio>
#include <ctime>
#include <string>
#include <vector>

#include "RestApiHandlers.h"
#include "RestJson.h"

#include "amule.h"
#include "ClientRef.h"
#include "DownloadCommand.h"
#include "DownloadQueue.h"
#include "KnownFile.h"
#include "IP2Country.h"
#include "PartFile.h"
#include "Preferences.h"
#include "SearchFile.h"
#include "SearchList.h"
#include "SharedFileList.h"
#include "Statistics.h"
#include "UploadStatsJob.h"
#include "UploadQueue.h"
#include "updownclient.h"
#include "kademlia/kademlia/Kademlia.h"
#include <common/Format.h>
#include <tags/FileTags.h> // ED2KFTSTR_* search terms

namespace RestApi
{
namespace
{

constexpr std::size_t kMaxDownloadsListed = 200;
constexpr std::size_t kMaxUploadsListed = 100;
constexpr std::size_t kMaxQueryBytes = 255;
constexpr unsigned kDefaultPageSize = 50;
constexpr unsigned kMaxPageSize = 200;
// A list stops growing once its body passes this, well under the server's response cap, so a page
// of long or escape-heavy file names is cut short rather than refused.
constexpr std::size_t kBodyBudget = 40 * 1024;

Response Error(unsigned status, std::string_view message)
{
	RestJson::Writer w;
	w.BeginObject();
	w.Field("error", message);
	w.EndObject();
	return { status, w.Take() };
}

std::string ToUtf8(const wxString &s)
{
	return std::string(s.utf8_str());
}

std::string HashHex(const CMD4Hash &hash)
{
	std::string hex = hash.EncodeSTL();
	std::transform(hex.begin(), hex.end(), hex.begin(), [](unsigned char c) {
		return static_cast<char>(c >= 'A' && c <= 'F' ? c - 'A' + 'a' : c);
	});
	return hex;
}

// Strict: exactly 32 hexadecimal digits, nothing else.
bool ParseHash(const std::string &text, CMD4Hash &hash)
{
	return text.size() == 32 && hash.Decode(text);
}

// The small, stable set of status strings of /downloads.
const char *DownloadStatus(const CPartFile &file)
{
	switch (file.GetStatus()) {
	case PS_READY:
	case PS_EMPTY:
		return file.GetTransferingSrcCount() > 0 ? "downloading" : "waiting";
	case PS_WAITING_FOR_HASH:
	case PS_HASHING:
		return "hashing";
	case PS_ERROR:
		return "error";
	case PS_INSUFFICIENT:
		return "insufficient_space";
	case PS_PAUSED:
		return file.IsStopped() ? "stopped" : "paused";
	case PS_COMPLETING:
		return "completing";
	case PS_COMPLETE:
		return "completed";
	case PS_ALLOCATING:
		return "allocating";
	default:
		return "unknown";
	}
}

const char *DownloadPriority(const CPartFile &file)
{
	if (file.IsAutoDownPriority()) {
		return "auto";
	}
	switch (file.GetDownPriority()) {
	case PR_VERY_LOW:
		return "very_low";
	case PR_LOW:
		return "low";
	case PR_HIGH:
		return "high";
	case PR_VERYHIGH:
		return "very_high";
	default:
		return "normal";
	}
}

struct QueryParam
{
	std::string key;
	std::string value;
};

// Parses key=value pairs without percent-decoding; the API only takes plain numbers.
bool ParseQuery(const std::string &query, std::vector<QueryParam> &params)
{
	if (query.empty()) {
		return true;
	}
	if (query.size() > kMaxQueryBytes) {
		return false;
	}
	std::size_t pos = 0;
	while (pos <= query.size()) {
		std::size_t end = query.find('&', pos);
		if (end == std::string::npos) {
			end = query.size();
		}
		const std::string pair = query.substr(pos, end - pos);
		const std::size_t eq = pair.find('=');
		if (eq == std::string::npos || eq == 0 || pair.find('%') != std::string::npos ||
			pair.find('+') != std::string::npos) {
			return false;
		}
		QueryParam p{ pair.substr(0, eq), pair.substr(eq + 1) };
		for (const auto &other : params) {
			if (other.key == p.key) {
				return false;
			}
		}
		params.push_back(std::move(p));
		pos = end + 1;
	}
	return true;
}

bool ParseBody(const Request &req, std::vector<RestJson::Field> &fields)
{
	return RestJson::FlatObjectReader(req.body).Read(fields);
}

const RestJson::Field *FindField(const std::vector<RestJson::Field> &fields, std::string_view key)
{
	for (const auto &f : fields) {
		if (f.key == key) {
			return &f;
		}
	}
	return nullptr;
}

bool OnlyKnownFields(
	const std::vector<RestJson::Field> &fields, std::initializer_list<std::string_view> known)
{
	for (const auto &f : fields) {
		if (std::find(known.begin(), known.end(), f.key) == known.end()) {
			return false;
		}
	}
	return true;
}

// The one search this API owns; main thread only.
struct OwnedSearch
{
	uint32 id = 0;
	std::string query;
	const char *network = "kad";
};
OwnedSearch s_search;

void CloseOwnedSearch()
{
	if (s_search.id != 0 && theApp->searchlist) {
		theApp->searchlist->RemoveResults(s_search.id);
	}
	s_search = OwnedSearch();
}

} // namespace

Response Stats(const Request &)
{
	RestJson::Writer w;
	w.BeginObject();
	w.Field("download_rate", theStats::GetDisplayDownloadRate());
	w.Field("upload_rate", theStats::GetDisplayUploadRate());
	w.Field("session_downloaded", theStats::GetSessionReceivedBytes());
	w.Field("session_uploaded", theStats::GetSessionSentBytes());
	// The totals already include the current session.
	w.Field("total_downloaded", theStats::GetTotalReceivedBytes());
	w.Field("total_uploaded", theStats::GetTotalSentBytes());
	w.Field("active_uploads", theStats::GetActiveUploadsCount());
	w.Field("downloading_sources", theStats::GetDownloadingSources());
	w.Field("waiting_clients", theStats::GetWaitingUserCount());
	w.FieldBool("kad_connected", Kademlia::CKademlia::IsConnected());
	w.EndObject();
	return { 200, w.Take() };
}

Response DownloadsList(const Request &req)
{
	std::vector<QueryParam> params;
	if (!ParseQuery(req.query, params) || !params.empty()) {
		return Error(400, "unexpected query parameters");
	}
	// O(queue): the queue holds part files only; completed downloads are not copied.
	std::vector<CPartFile *> files;
	theApp->downloadqueue->CopyFileList(files, false);

	RestJson::Writer w;
	w.BeginObject();
	w.Key("downloads");
	w.BeginArray();
	std::size_t total = 0;
	std::size_t listed = 0;
	for (const CPartFile *f : files) {
		if (f->IsCompleted()) {
			continue;
		}
		++total;
		if (listed >= kMaxDownloadsListed || w.Str().size() >= kBodyBudget) {
			continue;
		}
		++listed;
		w.BeginObject();
		w.Field("hash", HashHex(f->GetFileHash()));
		w.Field("name", ToUtf8(f->GetFileName().GetPrintable()));
		w.Field("size", f->GetFileSize());
		w.Field("completed_size", f->GetCompletedSize());
		w.Field("speed", static_cast<std::uint64_t>(f->GetKBpsDown() * 1024.0f));
		w.Field("status", DownloadStatus(*f));
		w.Field("sources", f->GetSourceCount());
		w.Field("transferring_sources", f->GetTransferingSrcCount());
		w.Field("priority", DownloadPriority(*f));
		w.EndObject();
	}
	w.EndArray();
	w.Field("total", total);
	w.FieldBool("truncated", total > listed);
	w.EndObject();
	return { 200, w.Take() };
}

Response DownloadAdd(const Request &req)
{
	std::vector<RestJson::Field> fields;
	if (!ParseBody(req, fields) || !OnlyKnownFields(fields, { "hash", "category" })) {
		return Error(400, "expected a JSON object with \"hash\" and optional \"category\"");
	}
	const auto *hashField = FindField(fields, "hash");
	CMD4Hash hash;
	if (!hashField || hashField->type != RestJson::Field::String || !ParseHash(hashField->text, hash)) {
		return Error(400, "\"hash\" must be 32 hexadecimal digits");
	}
	std::uint64_t category = 0;
	if (const auto *cat = FindField(fields, "category")) {
		if (cat->type != RestJson::Field::Number || !RestJson::ParseUint(cat->text, 255, category)) {
			return Error(400, "\"category\" must be a small non-negative integer");
		}
	}
	if (category >= theApp->glob_prefs->GetCatCount()) {
		return Error(400, "no such category");
	}

	// O(queue) scan of the download queue only.
	const CPartFile *queued = theApp->downloadqueue->GetFileByID(hash);
	if (queued && !queued->IsCompleted()) {
		return Error(409, "already in the download queue");
	}
	// Scans the open search results (bounded per search); the shared-file check inside the core
	// is a hash-map lookup.
	if (!theApp->searchlist->AddFileToDownloadByHash(hash, static_cast<uint8>(category))) {
		return Error(404, "no open search holds this result");
	}
	const CPartFile *added = theApp->downloadqueue->GetFileByID(hash);
	if (!added || added->IsCompleted()) {
		return Error(409, "file is already shared or complete, or could not be added");
	}
	RestJson::Writer w;
	w.BeginObject();
	w.Field("hash", HashHex(hash));
	w.Field("status", "queued");
	w.EndObject();
	return { 202, w.Take() };
}

namespace
{

Response PartFileCommand(const Request &req, DownloadCommand command)
{
	CMD4Hash hash;
	if (!ParseHash(req.param, hash)) {
		return Error(400, "hash must be 32 hexadecimal digits");
	}
	if (!req.body.empty()) {
		std::vector<RestJson::Field> fields;
		if (!ParseBody(req, fields) || !fields.empty()) {
			return Error(400, "this command takes no parameters");
		}
	}
	// O(queue) scan of the download queue only.
	CPartFile *file = theApp->downloadqueue->GetFileByID(hash);
	if (!file) {
		return Error(404, "no such download");
	}
	if (file->IsCompleted()) {
		return Error(409, "download is already complete");
	}
	const char *status = nullptr;
	switch (command) {
	case DownloadCommand::Pause:
		file->PauseFile();
		status = DownloadStatus(*file);
		break;
	case DownloadCommand::Resume:
		file->ResumeFile();
		file->SavePartFile();
		status = DownloadStatus(*file);
		break;
	case DownloadCommand::Cancel:
		if (!CanCancelDownload(file->GetStatus())) {
			return Error(409, "cannot cancel a hashing or finishing download");
		}
		if (thePrefs::StartNextFile() && file->GetStatus() != PS_PAUSED) {
			theApp->downloadqueue->StartNextFile(file);
		}
		file->Delete(); // frees the object
		file = nullptr;
		status = "cancelled";
		break;
	default:
		return Error(500, "unsupported command");
	}
	RestJson::Writer w;
	w.BeginObject();
	w.Field("hash", HashHex(hash));
	w.Field("status", status);
	w.EndObject();
	return { 200, w.Take() };
}

} // namespace

Response DownloadPause(const Request &req)
{
	return PartFileCommand(req, DownloadCommand::Pause);
}

Response DownloadResume(const Request &req)
{
	return PartFileCommand(req, DownloadCommand::Resume);
}

Response DownloadCancel(const Request &req)
{
	return PartFileCommand(req, DownloadCommand::Cancel);
}

Response UploadsList(const Request &req)
{
	std::vector<QueryParam> params;
	if (!ParseQuery(req.query, params) || !params.empty()) {
		return Error(400, "unexpected query parameters");
	}
	struct Item
	{
		CMD4Hash hash;
		wxString name;
		std::uint64_t rate;
		std::uint64_t sessionUp;
		std::uint32_t clientId;
		wxString peerName;
		wxString software;
		CNetworkAddress address;
		std::uint16_t port;
	};
	std::vector<Item> items;
	std::size_t count = 0;
	{
		// Only the uploading list (a handful of slots) is read, never the waiting list. The lock
		// is shared with the upload disk thread, so it is held just long enough to copy at most
		// kMaxUploadsListed small items; nothing is formatted under it.
		wxMutexLocker lock(theApp->uploadqueue->GetUploadingListLock());
		const CClientRefList &list = theApp->uploadqueue->GetUploadingList();
		count = list.size();
		for (const CClientRef &client : list) {
			if (items.size() >= kMaxUploadsListed) {
				break;
			}
			// The file pointer is the client's own; no lookup by hash is done.
			const CKnownFile *file = client.GetUploadFile();
			const CUpDownClient *raw = client.GetClient();
			if (!file || !raw) {
				continue;
			}
			items.push_back({ file->GetFileHash(),
				file->GetFileName().GetPrintable(),
				client.GetUploadDatarate(),
				raw->GetSessionUp(),
				raw->ECID(),
				raw->GetUserName().Left(256),
				raw->GetClientVerString().Left(256),
				raw->GetUserAddress(),
				raw->GetUserPort() });
		}
	}
	RestJson::Writer w;
	w.BeginObject();
	w.Key("uploads");
	w.BeginArray();
	std::size_t listed = 0;
	for (const auto &item : items) {
		const auto address = item.address.Unmapped();
		std::string country;
		if (auto resolver = theApp->GetIP2Country()) {
			country = ToUtf8(resolver->GetCountryCode(address));
		}
		RestJson::Writer row;
		row.BeginObject();
		row.Field("hash", HashHex(item.hash));
		row.Field("name", ToUtf8(item.name));
		row.Field("upload_rate", item.rate);
		row.Field("session_uploaded", item.sessionUp);
		row.Key("client");
		row.BeginObject();
		row.Field("id", std::to_string(item.clientId));
		row.Field("name", ToUtf8(item.peerName));
		row.Field("software", ToUtf8(item.software));
		row.Field("address", address.IsAbsent() ? std::string() : address.ToString());
		row.Field("port", item.port);
		row.Field("country", country);
		row.EndObject();
		row.EndObject();
		if (w.Str().size() + row.Str().size() + 1 >= kBodyBudget) {
			break;
		}
		++listed;
		w.Object(row);
	}
	w.EndArray();
	w.Field("count", count);
	w.FieldBool("truncated", count > listed);
	const auto resolver = theApp->GetIP2Country();
	std::string source;
	if (resolver && resolver->IsEnabled()) {
		const auto &loaded = thePrefs::GetGeoIPLoadedSource();
		source = loaded == "dbip" ? "dbip" : loaded == "maxmind" ? "maxmind" : "custom";
	}
	w.Field("geoip_source", source);
	w.EndObject();
	return { 200, w.Take() };
}

Response SearchGet(const Request &req)
{
	std::vector<QueryParam> params;
	if (!ParseQuery(req.query, params)) {
		return Error(400, "malformed query string");
	}
	std::uint64_t offset = 0;
	std::uint64_t limit = kDefaultPageSize;
	for (const auto &p : params) {
		if (p.key == "offset") {
			if (!RestJson::ParseUint(p.value, 1000000, offset)) {
				return Error(400, "invalid offset");
			}
		} else if (p.key == "limit") {
			if (!RestJson::ParseUint(p.value, kMaxPageSize, limit) || limit == 0) {
				return Error(400, "limit must be between 1 and 200");
			}
		} else {
			return Error(400, "unknown query parameter");
		}
	}

	const bool known = s_search.id != 0 && theApp->searchlist->IsKnownSearchId(s_search.id);
	const char *state = s_search.id == 0 ? "none" : !known ? "failed" : "done";
	if (known) {
		state = theApp->searchlist->GetSearchLifecycleStateById(s_search.id) ==
					CSearchList::SEARCH_LIFECYCLE_RUNNING
				? "running"
				: "done";
	}

	RestJson::Writer w;
	w.BeginObject();
	w.Key("search_id");
	if (s_search.id) {
		w.Uint(s_search.id);
	} else {
		w.Null();
	}
	w.Field("state", state);
	w.Field("query", s_search.query);
	w.Field("network", s_search.network);
	w.Field("progress", known ? theApp->searchlist->GetSearchLifecyclePercentById(s_search.id) : 0);
	// Results come in the order the search list stored them (arrival order), which is stable
	// while the search lives. Only the requested page is touched.
	static const CSearchResultList empty;
	const CSearchResultList &results = known ? theApp->searchlist->GetSearchResults(s_search.id) : empty;
	const std::size_t total = results.size();
	w.Field("total", total);
	w.Field("offset", offset);
	w.Field("limit", limit);
	const std::size_t first = std::min<std::uint64_t>(offset, total);
	const std::size_t last = std::min<std::uint64_t>(first + limit, total);
	w.Key("results");
	w.BeginArray();
	std::size_t next = first;
	for (; next < last && w.Str().size() < kBodyBudget; ++next) {
		const CSearchFile *file = results[next];
		w.BeginObject();
		w.Field("hash", HashHex(file->GetFileHash()));
		w.Field("name", ToUtf8(file->GetFileName().GetPrintable()));
		w.Field("size", file->GetFileSize());
		w.Field("sources", file->GetSourceCount());
		w.Field("complete_sources", file->GetCompleteSourceCount());
		w.EndObject();
	}
	w.EndArray();
	w.Key("next_offset");
	if (next < total) {
		w.Uint(next);
	} else {
		w.Null();
	}
	w.EndObject();
	return { 200, w.Take() };
}

Response SearchStart(const Request &req)
{
	std::vector<RestJson::Field> fields;
	if (!ParseBody(req, fields) ||
		!OnlyKnownFields(fields, { "q", "network", "type", "min_size", "max_size", "min_sources" })) {
		return Error(400,
			"expected a JSON object with \"q\" and optional network, type, min_size, "
			"max_size, min_sources");
	}
	CSearchList::CSearchParams params;

	const auto *q = FindField(fields, "q");
	if (!q || q->type != RestJson::Field::String) {
		return Error(400, "\"q\" is required and must be a string");
	}
	std::string query = q->text;
	const auto trim = [](unsigned char c) { return c != ' ' && c != '\t'; };
	query.erase(query.begin(), std::find_if(query.begin(), query.end(), trim));
	query.erase(std::find_if(query.rbegin(), query.rend(), trim).base(), query.end());
	if (query.empty() || query.size() > kMaxQueryBytes || !RestJson::IsValidUtf8(query) ||
		std::any_of(
			query.begin(), query.end(), [](unsigned char c) { return c < 0x20 || c == 0x7F; })) {
		return Error(400, "\"q\" must be 1 to 255 bytes of valid text without control characters");
	}
	params.searchString = wxString::FromUTF8(query.data(), query.size());

	SearchType type = KadSearch;
	const char *network = "kad";
	if (const auto *n = FindField(fields, "network")) {
		if (n->type != RestJson::Field::String) {
			return Error(400, "\"network\" must be kad, global or local");
		}
		if (n->text == "kad") {
			type = KadSearch;
		} else if (n->text == "global") {
			type = GlobalSearch;
			network = "global";
		} else if (n->text == "local") {
			type = LocalSearch;
			network = "local";
		} else {
			return Error(400, "\"network\" must be kad, global or local");
		}
	}

	if (const auto *t = FindField(fields, "type")) {
		static const std::pair<const char *, const wxChar *> kTypes[] = {
			{ "any", wxT("") },
			{ "audio", ED2KFTSTR_AUDIO },
			{ "video", ED2KFTSTR_VIDEO },
			{ "image", ED2KFTSTR_IMAGE },
			{ "document", ED2KFTSTR_DOCUMENT },
			{ "program", ED2KFTSTR_PROGRAM },
			{ "archive", ED2KFTSTR_ARCHIVE },
			{ "cdimage", ED2KFTSTR_CDIMAGE },
		};
		bool found = false;
		if (t->type == RestJson::Field::String) {
			for (const auto &entry : kTypes) {
				if (t->text == entry.first) {
					params.typeText = entry.second;
					found = true;
				}
			}
		}
		if (!found) {
			return Error(400,
				"\"type\" must be one of any, audio, video, image, document, program, "
				"archive, cdimage");
		}
	}

	std::uint64_t minSize = 0, maxSize = 0, minSources = 0;
	for (const auto &spec : { std::pair<const char *, std::uint64_t *>{ "min_size", &minSize },
		     std::pair<const char *, std::uint64_t *>{ "max_size", &maxSize },
		     std::pair<const char *, std::uint64_t *>{ "min_sources", &minSources } }) {
		if (const auto *f = FindField(fields, spec.first)) {
			const std::uint64_t cap =
				std::string(spec.first) == "min_sources" ? UINT32_MAX : INT64_MAX;
			if (f->type != RestJson::Field::Number ||
				!RestJson::ParseUint(f->text, cap, *spec.second)) {
				return Error(
					400, std::string(spec.first) + " must be a non-negative integer");
			}
		}
	}
	if (maxSize != 0 && minSize > maxSize) {
		return Error(400, "min_size must not exceed max_size");
	}
	params.minSize = minSize;
	params.maxSize = maxSize;
	params.availability = static_cast<uint32_t>(minSources);

	const bool networkDown =
		type == KadSearch ? !Kademlia::CKademlia::IsRunning() : !theApp->IsConnectedED2K();

	// Refused before anything is released, so an unavailable network keeps the current search.
	if (networkDown) {
		return Error(409, type == KadSearch ? "Kad is not running" : "eD2k is not connected");
	}

	// Free the previous REST search (and its results) first: a Kad search for the same keyword is
	// rejected while the old one is alive, and the results memory is released before the new
	// search can grow. A start the core then refuses therefore leaves no search.
	CloseOwnedSearch();

	// Same core path as the multi-search EC start: the daemon allocates the id, and a Kad search
	// replaces it with its own. Not entered in the EC client registry, so EC's LRU of 20 never
	// evicts this search and this search never evicts an EC one.
	uint32 id = theApp->searchlist->AllocateEd2kId();
	const wxString error = theApp->searchlist->StartNewSearch(&id, type, params);
	if (!error.IsEmpty()) {
		return Error(400, ToUtf8(error));
	}
	s_search.id = id;
	s_search.query = query;
	s_search.network = network;

	RestJson::Writer w;
	w.BeginObject();
	w.Field("search_id", id);
	w.EndObject();
	return { 202, w.Take() };
}

Response SearchStop(const Request &req)
{
	if (!req.body.empty() || !req.query.empty()) {
		return Error(400, "this command takes no parameters");
	}
	CloseOwnedSearch();
	return { 204, std::string() };
}

void ReleaseSearch()
{
	CloseOwnedSearch();
}

namespace
{

const char *UploadStatsStateName(UploadStats::State state)
{
	switch (state) {
	case UploadStats::State::InProgress:
		return "IN PROGRESS";
	case UploadStats::State::Done:
		return "DONE";
	default:
		return "NONE";
	}
}

Response UploadStatsStatusResponse(unsigned status)
{
	const UploadStats::Status s = UploadStats::GetStatus();
	RestJson::Writer w;
	w.BeginObject();
	w.Field("status", UploadStatsStateName(s.state));
	auto time = [&w](std::string_view key, std::time_t t) {
		w.Key(key);
		if (t > 0) {
			w.String(UploadStats::FormatUtc(t));
		} else {
			w.Null();
		}
	};
	time("started_utc", s.started);
	time("previous_started_utc", s.previousStarted);
	w.Key("last_outcome");
	if (s.lastOutcome.empty()) {
		w.Null();
	} else {
		w.String(s.lastOutcome);
	}
	w.EndObject();
	return { status, w.Take() };
}

} // namespace

Response UploadStatsStatus(const Request &req)
{
	if (!req.body.empty() || !req.query.empty()) {
		return Error(400, "this endpoint takes no parameters");
	}
	return UploadStatsStatusResponse(200);
}

Response UploadStatsGet(const Request &req)
{
	if (!req.body.empty() || !req.query.empty()) {
		return Error(400, "this endpoint takes no parameters");
	}
	std::FILE *f = std::fopen(UploadStats::ResultPath().c_str(), "rb");
	if (!f) {
		return Error(404, "no upload stats available");
	}
	std::string body;
	char buf[16384];
	std::size_t n;
	while ((n = std::fread(buf, 1, sizeof(buf), f)) > 0) {
		if (body.size() + n > UploadStats::kMaxResultBytes) {
			std::fclose(f);
			return Error(500, "upload stats file too large");
		}
		body.append(buf, n);
	}
	const bool failed = std::ferror(f) != 0;
	std::fclose(f);
	if (failed) {
		return Error(500, "cannot read the upload stats file");
	}
	return { 200, std::move(body) };
}

Response UploadStatsStart(const Request &req)
{
	if (!req.body.empty() || !req.query.empty()) {
		return Error(400, "this command takes no parameters");
	}
	bool alreadyRunning = false;
	if (!UploadStats::Start(alreadyRunning)) {
		return alreadyRunning ? Error(409, "an upload stats calculation is already running")
				      : Error(500, "cannot start the upload stats calculation");
	}
	return UploadStatsStatusResponse(202);
}

Response UploadStatsCancel(const Request &req)
{
	if (!req.body.empty() || !req.query.empty()) {
		return Error(400, "this command takes no parameters");
	}
	UploadStats::CancelOrDelete();
	return UploadStatsStatusResponse(200);
}

} // namespace RestApi

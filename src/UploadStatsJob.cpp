// Copyright (c) 2026 aMule Team
// SPDX-License-Identifier: GPL-2.0-or-later

#include "config.h"

#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <deque>
#include <memory>
#include <mutex>
#include <system_error>
#include <thread>
#include <utility>
#include <vector>

#include <wx/app.h>

#include "UploadStatsJob.h"
#include "RestJson.h"

#include "amule.h"
#include "KnownFile.h"
#include "SharedFileList.h"

namespace UploadStats
{
namespace
{

constexpr std::size_t kSliceFiles = 256;
constexpr std::chrono::minutes kTimeout(5);
constexpr const char *kResultName = "upload_stats.dat";
constexpr const char *kTmpName = "upload_stats.dat.tmp";
constexpr const char *kHeaderPrefix = "{\"started_utc\":\"";

struct Row
{
	std::string name;
	std::uint64_t size;
	std::uint64_t uploaded;
	std::uint32_t requests;
	std::uint32_t accepted;
	std::time_t lastUpload;
	std::time_t sharedSince;
};

// Shared by the main-thread slices and the worker; every field is guarded by g_mutex.
struct Job
{
	std::deque<std::vector<Row>> queue;
	bool inputDone = false;
	bool cancel = false;
	std::string outcome; // why cancel was set
	std::time_t started = 0;
	std::chrono::steady_clock::time_point deadline;
	// Main thread only: where the next slice starts.
	CMD4Hash cursor;
	bool first = true;
};

std::mutex g_mutex;
std::condition_variable g_wake;
std::string g_dir;
std::shared_ptr<Job> g_job; // the running job, null when idle
std::time_t g_resultStarted = 0;
std::string g_lastOutcome;
std::thread g_thread; // main thread only

std::string PathOf(const char *name)
{
	return g_dir + "/" + name;
}

// Howard Hinnant's civil-date algorithms: portable, no timegm/gmtime_r needed.
std::int64_t DaysFromCivil(std::int64_t y, unsigned m, unsigned d)
{
	y -= m <= 2;
	const std::int64_t era = (y >= 0 ? y : y - 399) / 400;
	const unsigned yoe = static_cast<unsigned>(y - era * 400);
	const unsigned doy = (153 * (m > 2 ? m - 3 : m + 9) + 2) / 5 + d - 1;
	const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
	return era * 146097 + static_cast<std::int64_t>(doe) - 719468;
}

void CivilFromDays(std::int64_t z, std::int64_t &y, unsigned &m, unsigned &d)
{
	z += 719468;
	const std::int64_t era = (z >= 0 ? z : z - 146096) / 146097;
	const unsigned doe = static_cast<unsigned>(z - era * 146097);
	const unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
	const unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
	const unsigned mp = (5 * doy + 2) / 153;
	d = doy - (153 * mp + 2) / 5 + 1;
	m = mp < 10 ? mp + 3 : mp - 9;
	y = static_cast<std::int64_t>(yoe) + era * 400 + (m <= 2);
}

void TimeField(RestJson::Writer &w, std::string_view key, std::time_t t)
{
	w.Key(key);
	if (t > 0) {
		w.String(FormatUtc(t));
	} else {
		w.Null();
	}
}

std::string RowJson(const Row &r)
{
	RestJson::Writer w;
	w.BeginObject();
	w.Field("name", r.name);
	w.Field("size", r.size);
	w.Field("uploaded", r.uploaded);
	w.Field("requests", static_cast<std::uint64_t>(r.requests));
	w.Field("accepted", static_cast<std::uint64_t>(r.accepted));
	TimeField(w, "last_uploaded_utc", r.lastUpload);
	TimeField(w, "shared_since_utc", r.sharedSince);
	w.EndObject();
	return w.Take();
}

// Reads the start time from the first line of a stored result; 0 if there is none.
std::time_t ReadResultStart(const std::string &path)
{
	std::FILE *f = std::fopen(path.c_str(), "rb");
	if (!f) {
		return 0;
	}
	char buf[64];
	const std::size_t n = std::fread(buf, 1, sizeof(buf), f);
	std::fclose(f);
	const std::string head(buf, n);
	const std::string prefix(kHeaderPrefix);
	if (head.compare(0, prefix.size(), prefix) != 0 || head.size() < prefix.size() + 21 ||
		head[prefix.size() + 20] != '"') {
		return 0;
	}
	return ParseUtc(head.substr(prefix.size(), 20));
}

bool FileExists(const std::string &path)
{
	std::FILE *f = std::fopen(path.c_str(), "rb");
	if (f) {
		std::fclose(f);
	}
	return f != nullptr;
}

// Worker thread: drains the slices into the .tmp, then publishes or discards it.
void Work(std::shared_ptr<Job> job, std::string tmpPath, std::string resultPath)
{
	std::FILE *f = std::fopen(tmpPath.c_str(), "wb");
	std::string fail = f ? std::string() : std::string("error");
	std::size_t written = 0;
	std::uint64_t count = 0;
	auto put = [&](const std::string &s) {
		if (!fail.empty()) {
			return;
		}
		written += s.size();
		if (written > kMaxResultBytes || std::fwrite(s.data(), 1, s.size(), f) != s.size()) {
			fail = "error";
		}
	};
	put(std::string(kHeaderPrefix) + FormatUtc(job->started) + "\",\n\"files\":[");
	while (fail.empty()) {
		std::vector<Row> slice;
		{
			std::unique_lock<std::mutex> lock(g_mutex);
			g_wake.wait_until(lock, job->deadline, [&] {
				return job->cancel || job->inputDone || !job->queue.empty();
			});
			if (job->cancel) {
				fail = job->outcome;
				break;
			}
			if (job->queue.empty() && !job->inputDone) {
				job->cancel = true; // stops the main-thread slices too
				job->outcome = fail = "timeout";
				break;
			}
			if (job->queue.empty()) {
				break; // all input written
			}
			slice = std::move(job->queue.front());
			job->queue.pop_front();
		}
		for (const auto &row : slice) {
			put((count++ ? ",\n" : "\n") + RowJson(row));
		}
		if (std::chrono::steady_clock::now() >= job->deadline) {
			std::lock_guard<std::mutex> lock(g_mutex);
			job->cancel = true;
			job->outcome = fail = "timeout";
		}
	}
	put("\n],\"count\":" + std::to_string(count) + ",\"finished_utc\":\"" +
		FormatUtc(std::time(nullptr)) + "\"}\n");
	if (f && std::fclose(f) != 0 && fail.empty()) {
		fail = "error";
	}

	std::lock_guard<std::mutex> lock(g_mutex);
	job->cancel = true; // no more slices, whatever the outcome
	if (fail.empty()) {
		std::remove(resultPath.c_str());
		if (std::rename(tmpPath.c_str(), resultPath.c_str()) == 0) {
			g_resultStarted = job->started;
		} else {
			fail = "error";
			g_resultStarted = 0;
		}
	}
	if (!fail.empty()) {
		std::remove(tmpPath.c_str());
	}
	g_lastOutcome = fail;
	if (g_job == job) {
		g_job.reset();
	}
}

// Main thread: hands one bounded slice of the shared files to the worker and schedules the next.
void Step(std::shared_ptr<Job> job)
{
	{
		std::lock_guard<std::mutex> lock(g_mutex);
		if (job->cancel) {
			return;
		}
	}
	std::vector<CKnownFile *> files;
	bool more = false;
	if (theApp && theApp->sharedfiles) {
		more = theApp->sharedfiles->CopyFilesAfter(job->cursor, job->first, kSliceFiles, files);
	}
	job->first = false;
	std::vector<Row> rows;
	for (const CKnownFile *file : files) {
		const std::uint64_t uploaded = file->statistic.GetAllTimeTransferred();
		if (uploaded == 0) {
			continue;
		}
		rows.push_back({ std::string(file->GetFileName().GetPrintable().utf8_str()),
			file->GetFileSize(),
			uploaded,
			file->statistic.GetAllTimeRequests(),
			file->statistic.GetAllTimeAccepts(),
			file->GetLastUpload(),
			file->GetDateShared() });
	}
	if (!files.empty()) {
		job->cursor = files.back()->GetFileHash();
	}
	{
		std::lock_guard<std::mutex> lock(g_mutex);
		if (!rows.empty()) {
			job->queue.push_back(std::move(rows));
		}
		job->inputDone = !more;
	}
	g_wake.notify_all();
	if (more) {
		wxTheApp->CallAfter([job] { Step(job); });
	}
}

// Main thread: waits for a worker that has finished or been told to stop.
void JoinWorker()
{
	if (g_thread.joinable()) {
		g_thread.join();
	}
}

void StopRunning(const char *outcome)
{
	{
		std::lock_guard<std::mutex> lock(g_mutex);
		if (g_job && !g_job->cancel) {
			g_job->cancel = true;
			g_job->outcome = outcome;
		}
	}
	g_wake.notify_all();
	JoinWorker();
}

} // namespace

std::string FormatUtc(std::time_t t)
{
	const std::int64_t secs = static_cast<std::int64_t>(t);
	std::int64_t days = secs / 86400;
	std::int64_t rem = secs % 86400;
	if (rem < 0) {
		rem += 86400;
		--days;
	}
	std::int64_t y;
	unsigned m;
	unsigned d;
	CivilFromDays(days, y, m, d);
	char buf[32];
	std::snprintf(buf,
		sizeof(buf),
		"%04lld-%02u-%02uT%02u:%02u:%02uZ",
		static_cast<long long>(y),
		m,
		d,
		static_cast<unsigned>(rem / 3600),
		static_cast<unsigned>(rem / 60 % 60),
		static_cast<unsigned>(rem % 60));
	return buf;
}

std::time_t ParseUtc(const std::string &text)
{
	int y;
	unsigned mo;
	unsigned d;
	unsigned h;
	unsigned mi;
	unsigned s;
	char z;
	if (text.size() != 20 ||
		std::sscanf(text.c_str(), "%4d-%2u-%2uT%2u:%2u:%2u%c", &y, &mo, &d, &h, &mi, &s, &z) != 7 ||
		z != 'Z' || mo < 1 || mo > 12 || d < 1 || d > 31 || h > 23 || mi > 59 || s > 60) {
		return 0;
	}
	return static_cast<std::time_t>(DaysFromCivil(y, mo, d) * 86400 + h * 3600 + mi * 60 + s);
}

void Init(const std::string &configDir)
{
	std::string dir = configDir;
	while (dir.size() > 1 && dir.back() == '/') {
		dir.pop_back();
	}
	std::lock_guard<std::mutex> lock(g_mutex);
	g_dir = dir;
	std::remove(PathOf(kTmpName).c_str());
	g_resultStarted = ReadResultStart(PathOf(kResultName));
	g_lastOutcome.clear();
}

void Shutdown()
{
	StopRunning("cancelled");
}

Status GetStatus()
{
	std::lock_guard<std::mutex> lock(g_mutex);
	// The file may have been removed behind our back.
	if (g_resultStarted && !FileExists(PathOf(kResultName))) {
		g_resultStarted = 0;
	}
	Status s;
	s.lastOutcome = g_lastOutcome;
	if (g_job) {
		s.state = State::InProgress;
		s.started = g_job->started;
		s.previousStarted = g_resultStarted;
	} else if (g_resultStarted) {
		s.state = State::Done;
		s.started = g_resultStarted;
	}
	return s;
}

std::string ResultPath()
{
	std::lock_guard<std::mutex> lock(g_mutex);
	return PathOf(kResultName);
}

bool Start(bool &alreadyRunning)
{
	alreadyRunning = false;
	std::shared_ptr<Job> job;
	std::string tmpPath;
	std::string resultPath;
	{
		std::lock_guard<std::mutex> lock(g_mutex);
		if (g_job) {
			alreadyRunning = true;
			return false;
		}
	}
	JoinWorker(); // a finished worker is reaped before a new one starts
	{
		std::lock_guard<std::mutex> lock(g_mutex);
		if (g_dir.empty()) {
			return false;
		}
		job = std::make_shared<Job>();
		job->started = std::time(nullptr);
		job->deadline = std::chrono::steady_clock::now() + kTimeout;
		tmpPath = PathOf(kTmpName);
		resultPath = PathOf(kResultName);
		g_job = job;
		g_lastOutcome.clear();
	}
	try {
		g_thread = std::thread(Work, job, tmpPath, resultPath);
	} catch (const std::system_error &) {
		std::lock_guard<std::mutex> lock(g_mutex);
		g_job.reset();
		g_lastOutcome = "error";
		return false;
	}
	wxTheApp->CallAfter([job] { Step(job); });
	return true;
}

void CancelOrDelete()
{
	bool running;
	{
		std::lock_guard<std::mutex> lock(g_mutex);
		running = g_job != nullptr;
	}
	if (running) {
		StopRunning("cancelled");
		return;
	}
	JoinWorker();
	std::lock_guard<std::mutex> lock(g_mutex);
	std::remove(PathOf(kResultName).c_str());
	g_resultStarted = 0;
	g_lastOutcome.clear();
}

} // namespace UploadStats

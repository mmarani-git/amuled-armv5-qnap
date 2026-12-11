// Copyright (c) 2026 aMule Team
// SPDX-License-Identifier: GPL-2.0-or-later
//
// On-demand all-time upload statistics of the shared files, for the REST API.
//
// The one place the REST API walks the shared files, so it never happens inside a request: a
// started job reads the list on the main thread in slices of a fixed size (each O(log n + slice))
// and a single worker thread writes the result to <configdir>/upload_stats.dat.tmp. On success the
// worker replaces upload_stats.dat with it; on cancel, timeout or error the .tmp is deleted and
// the previous result is kept. At most one job runs at a time.
#ifndef UPLOADSTATSJOB_H
#define UPLOADSTATSJOB_H

#include <cstddef>
#include <ctime>
#include <string>

namespace UploadStats
{

enum class State
{
	None,
	InProgress,
	Done
};

struct Status
{
	State state = State::None;
	std::time_t started = 0;         // the running job (InProgress) or the stored result (Done)
	std::time_t previousStarted = 0; // InProgress only: the stored result, 0 if none
	std::string lastOutcome;         // "", "cancelled", "timeout" or "error": how the last job ended
};

// The worker gives up beyond this, so serving the file stays bounded.
constexpr std::size_t kMaxResultBytes = 8 * 1024 * 1024;

// Main thread. Removes a stale .tmp left by a crash and reads the stored result's start time.
void Init(const std::string &configDir);
// Main thread. Cancels a running job and waits for its worker.
void Shutdown();

// Any thread.
Status GetStatus();
std::string ResultPath();

// Main thread. Returns false if a job is already running or the worker cannot be started.
bool Start(bool &alreadyRunning);
// Main thread. Stops a running job (its .tmp is deleted, the stored result kept); when idle,
// deletes the stored result instead.
void CancelOrDelete();

// "YYYY-MM-DDTHH:MM:SSZ", and its inverse (0 when malformed).
std::string FormatUtc(std::time_t t);
std::time_t ParseUtc(const std::string &text);

} // namespace UploadStats

#endif // UPLOADSTATSJOB_H

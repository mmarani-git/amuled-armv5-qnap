// Copyright (c) 2026 aMule Team
// SPDX-License-Identifier: GPL-2.0-or-later
//
// On-demand all-time upload statistics of the shared files, for the REST API.
//
// The calculation reads shared files in bounded main-thread slices while a worker writes the
// result. The request completes only after publication. At most one calculation runs at a time.
#ifndef UPLOADSTATSJOB_H
#define UPLOADSTATSJOB_H

#include <cstddef>
#include <ctime>
#include <functional>
#include <string>

namespace UploadStats
{

// The worker gives up beyond this, so serving the file stays bounded.
constexpr std::size_t kMaxResultBytes = 8 * 1024 * 1024;

// Main thread. Removes a stale .tmp left by a crash.
void Init(const std::string &configDir);
// Main thread. Cancels a running job and waits for its worker.
void Shutdown();

// Any thread.
std::string ResultPath();

// Main thread. Returns false if a job is already running or the worker cannot be started.
// On success, completion runs on the worker with "" or an error outcome.
bool Start(bool &alreadyRunning, std::function<void(const std::string &)> completion);

// "YYYY-MM-DDTHH:MM:SSZ".
std::string FormatUtc(std::time_t t);

} // namespace UploadStats

#endif // UPLOADSTATSJOB_H

// Copyright (c) 2026 aMule Team
// SPDX-License-Identifier: GPL-2.0-or-later
// Request handlers of the embedded REST API. Every handler runs on the daemon's main thread unless
// noted, is bounded by a small constant or by the download queue, and never iterates the shared
// files or the waiting-client list. No Boost types here.
#ifndef RESTAPIHANDLERS_H
#define RESTAPIHANDLERS_H

#include <string>

namespace RestApi
{

struct Request
{
	std::string param; // the "*" segment of the route pattern, if any
	std::string query; // raw query string without '?'
	std::string body;
};

struct Response
{
	unsigned status = 200;
	std::string body;
};

Response Stats(const Request &);
Response DownloadsList(const Request &);
Response DownloadAdd(const Request &);
Response DownloadPause(const Request &);
Response DownloadResume(const Request &);
Response DownloadCancel(const Request &);
Response UploadsList(const Request &);
Response SearchGet(const Request &);
Response SearchStart(const Request &);
Response SearchStop(const Request &);

// Upload statistics (see UploadStatsJob.h). Status and Get are thread-safe and run on the Asio
// threads; Start and Cancel run on the main thread.
Response UploadStatsStatus(const Request &);
Response UploadStatsGet(const Request &);
Response UploadStatsStart(const Request &);
Response UploadStatsCancel(const Request &);

// Frees the REST-owned search. Called on shutdown, while the search list still exists.
void ReleaseSearch();

} // namespace RestApi

#endif // RESTAPIHANDLERS_H

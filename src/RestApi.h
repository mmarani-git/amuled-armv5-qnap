// Copyright (c) 2026 aMule Team
// SPDX-License-Identifier: GPL-2.0-or-later
// Opt-in lightweight REST API embedded in amuled. No Boost types are exposed here.
#ifndef RESTAPI_H
#define RESTAPI_H

#include <memory>

class wxString;

class CRestApi
{
public:
	CRestApi();
	~CRestApi();

	CRestApi(const CRestApi &) = delete;
	CRestApi &operator=(const CRestApi &) = delete;

	// Binds and starts serving on the daemon's Asio threads. Returns false, after logging
	// the reason, if the API cannot run (no EC password, bad address, bind failure).
	// Call from the main thread only. A non-empty webRoot names a directory served instead of
	// the embedded web UI (development only).
	bool Start(const wxString &address, unsigned port, const wxString &webRoot);

	// Closes the listener and every connection and wipes the tokens. Main thread only.
	// Call while the Asio service threads are still running.
	void Stop();

private:
	struct Impl;
	std::shared_ptr<Impl> m_impl;
};

#endif // RESTAPI_H

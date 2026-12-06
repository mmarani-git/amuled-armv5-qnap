// Copyright (c) 2026 aMule Team
// SPDX-License-Identifier: GPL-2.0-or-later
// Opt-in timing diagnostics for daemon initialization and EC handshake stages.
#ifndef TIMINGDIAGNOSTICS_H
#define TIMINGDIAGNOSTICS_H

#include "Logger.h"

#include <chrono>

class CTimingScope
{
public:
	explicit CTimingScope(const char *phase, unsigned connection = 0, unsigned request = 0)
	: m_phase(phase)
	, m_connection(connection)
	, m_request(request)
	, m_enabled(theLogger.TimingDiagnosticsEnabled())
	, m_start()
	{
		if (m_enabled) {
			theLogger.TimingDiagnostic(Label() + " begin");
			m_start = std::chrono::steady_clock::now();
		}
	}

	~CTimingScope()
	{
		if (m_enabled) {
			const auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(
				std::chrono::steady_clock::now() - m_start)
						.count();
			theLogger.TimingDiagnostic(Label() + wxString::Format(" elapsed_ms=%llu",
								     static_cast<unsigned long long>(ms)));
		}
	}

private:
	wxString Label() const
	{
		wxString result = wxString::FromUTF8(m_phase);
		if (m_connection) {
			result += wxString::Format(" connection=%u request=%u", m_connection, m_request);
		}
		return result;
	}

	const char *m_phase;
	unsigned m_connection;
	unsigned m_request;
	bool m_enabled;
	std::chrono::steady_clock::time_point m_start;
};

#endif

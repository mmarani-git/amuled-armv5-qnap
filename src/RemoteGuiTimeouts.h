//
// This file is part of the aMule Project.
//
// Copyright (c) 2003-2026 aMule Team ( https://amule-org.github.io )
//
// Any parts of this program derived from the xMule, lMule or eMule project,
// or contributed by third-party developers are copyrighted by their
// respective authors.
//
// This program is free software; you can redistribute it and/or modify
// it under the terms of the GNU General Public License as published by
// the Free Software Foundation; either version 2 of the License, or
// (at your option) any later version.
//
// This program is distributed in the hope that it will be useful,
// but WITHOUT ANY WARRANTY; without even the implied warranty of
// MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
// GNU General Public License for more details.
//
// You should have received a copy of the GNU General Public License
// along with this program; if not, write to the Free Software
// Foundation, Inc., 51 Franklin St, Fifth Floor, Boston, MA  02110-1301, USA
//

#ifndef REMOTE_GUI_TIMEOUTS_H
#define REMOTE_GUI_TIMEOUTS_H

#include <wx/config.h>

#include <limits>
#include <vector>

namespace RemoteGuiTimeouts
{
constexpr int DefaultConnectMs = 15000;
// A healthy link answers in milliseconds and the poll cycle is about 1 s, so 30 s
// gives a responsive daemon ample time to reply.
constexpr int DefaultReplyMs = 30000;
constexpr const char *ConnectKey = "/EC/ConnectTimeoutSeconds";
constexpr const char *ReplyKey = "/EC/ReplyTimeoutSeconds";

struct Values
{
	int connectMs = DefaultConnectMs;
	int replyMs = DefaultReplyMs;
};

inline int Read(wxConfigBase &config, const wxString &key, int defaultMs, std::vector<wxString> &invalid)
{
	wxString text;
	if (!config.Read(key, &text)) {
		return defaultMs;
	}

	long seconds = 0;
	if (!text.ToLong(&seconds) || seconds <= 0 || seconds > std::numeric_limits<int>::max() / 1000) {
		invalid.push_back(key);
		return defaultMs;
	}
	return static_cast<int>(seconds) * 1000;
}

inline Values Load(wxConfigBase &config, std::vector<wxString> &invalid)
{
	Values result;
	result.connectMs = Read(config, ConnectKey, DefaultConnectMs, invalid);
	result.replyMs = Read(config, ReplyKey, DefaultReplyMs, invalid);
	return result;
}
} // namespace RemoteGuiTimeouts

#endif

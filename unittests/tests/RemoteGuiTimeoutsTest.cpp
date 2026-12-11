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

#include <muleunit/test.h>
#include "RemoteGuiTimeouts.h"
#include <wx/fileconf.h>
#include <wx/sstream.h>

using namespace muleunit;

DECLARE_SIMPLE(RemoteGuiTimeouts)

TEST(RemoteGuiTimeouts, MissingSettingsPreserveDefaults)
{
	wxStringInputStream input("[EC]\n");
	wxFileConfig config(input);
	std::vector<wxString> invalid;
	const auto values = RemoteGuiTimeouts::Load(config, invalid);
	ASSERT_EQUALS(15000, values.connectMs);
	ASSERT_EQUALS(30000, values.replyMs);
	ASSERT_TRUE(invalid.empty());
}

TEST(RemoteGuiTimeouts, LoadsIndependentSettings)
{
	wxStringInputStream input("[EC]\nConnectTimeoutSeconds=120\nReplyTimeoutSeconds=45\n");
	wxFileConfig config(input);
	std::vector<wxString> invalid;
	const auto values = RemoteGuiTimeouts::Load(config, invalid);
	ASSERT_EQUALS(120000, values.connectMs);
	ASSERT_EQUALS(45000, values.replyMs);
	ASSERT_TRUE(invalid.empty());
}

TEST(RemoteGuiTimeouts, InvalidSettingsUseIndividualDefaults)
{
	wxStringInputStream input("[EC]\nConnectTimeoutSeconds=120\nReplyTimeoutSeconds=120\n");
	wxFileConfig config(input);
	for (const auto *text : { "", "0", "-1", "2.5", "junk", "2147484", "999999999999999999" }) {
		config.Write(RemoteGuiTimeouts::ConnectKey, wxString::FromUTF8(text));
		config.Write(RemoteGuiTimeouts::ReplyKey, wxString::FromUTF8(text));
		std::vector<wxString> invalid;
		const auto values = RemoteGuiTimeouts::Load(config, invalid);
		ASSERT_EQUALS(15000, values.connectMs);
		ASSERT_EQUALS(30000, values.replyMs);
		ASSERT_EQUALS(static_cast<size_t>(2), invalid.size());
		ASSERT_EQUALS(wxString(RemoteGuiTimeouts::ConnectKey), invalid[0]);
		ASSERT_EQUALS(wxString(RemoteGuiTimeouts::ReplyKey), invalid[1]);
	}
	config.Write(RemoteGuiTimeouts::ConnectKey, "2147483");
	config.Write(RemoteGuiTimeouts::ReplyKey, "-1");
	std::vector<wxString> invalid;
	auto values = RemoteGuiTimeouts::Load(config, invalid);
	ASSERT_EQUALS(2147483000, values.connectMs);
	ASSERT_EQUALS(30000, values.replyMs);
	ASSERT_EQUALS(static_cast<size_t>(1), invalid.size());
	ASSERT_EQUALS(wxString(RemoteGuiTimeouts::ReplyKey), invalid[0]);
	config.Write(RemoteGuiTimeouts::ReplyKey, "1");
	invalid.clear();
	values = RemoteGuiTimeouts::Load(config, invalid);
	ASSERT_EQUALS(1000, values.replyMs);
	ASSERT_TRUE(invalid.empty());
}

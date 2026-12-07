// Copyright (c) 2026 aMule Team
// SPDX-License-Identifier: GPL-2.0-or-later

#ifndef GEOIP_CACHE_SETTINGS_H
#define GEOIP_CACHE_SETTINGS_H

#include <cstdint>
#include <string_view>

namespace GeoIPCacheSettings
{
constexpr std::uint32_t kDefaultTTLSeconds = 3600;
constexpr std::uint32_t kDefaultMaxEntries = 500;

inline bool Parse(std::string_view text, std::uint32_t &value)
{
	if (text.empty()) {
		return false;
	}
	std::uint32_t parsed = 0;
	for (const char digit : text) {
		if (digit < '0' || digit > '9' || parsed > (2147483647u - (digit - '0')) / 10u) {
			return false;
		}
		parsed = parsed * 10u + (digit - '0');
	}
	value = parsed;
	return true;
}
} // namespace GeoIPCacheSettings

#endif

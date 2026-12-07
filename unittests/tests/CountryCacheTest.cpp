// Copyright (c) 2026 aMule Team
// SPDX-License-Identifier: GPL-2.0-or-later

#include <muleunit/test.h>
#include "geoip/CacheSettings.h"
#include "geoip/CountryCache.h"

using namespace muleunit;
DECLARE_SIMPLE(CountryCache)

namespace
{
CNetworkAddress IP(unsigned value)
{
	return CNetworkAddress::FromIPv4HostOrder(0xc0000200u + value);
}
} // namespace

TEST(CountryCache, FixedExpiryAndHitRecencyAreIndependent)
{
	CCountryCache cache(2, 1000);
	cache.Remember(IP(1), "it", 0);
	cache.Remember(IP(2), "de", 1);
	ASSERT_TRUE(cache.Lookup(IP(1), 2) != nullptr);
	cache.Remember(IP(3), "us", 3);
	ASSERT_TRUE(cache.Lookup(IP(2), 3) == nullptr);
	ASSERT_EQUALS(wxString("it"), *cache.Lookup(IP(1), 999));
	ASSERT_TRUE(cache.Lookup(IP(1), 1000) == nullptr);
	ASSERT_EQUALS(wxString("us"), *cache.Lookup(IP(3), 1000));
}

TEST(CountryCache, PrunesExpiredBeforeEvictingFreshAndStoresUnknown)
{
	CCountryCache cache(2, 1000);
	cache.Remember(IP(1), "it", 0);
	cache.Remember(IP(2), "", 900);
	ASSERT_TRUE(cache.Lookup(IP(1), 950) != nullptr);
	cache.Remember(IP(3), "de", 1000);
	ASSERT_TRUE(cache.Lookup(IP(1), 1000) == nullptr);
	ASSERT_TRUE(cache.Lookup(IP(2), 1000) != nullptr);
	ASSERT_TRUE(cache.Lookup(IP(2), 1000)->empty());
	cache.Prune(2000);
	ASSERT_EQUALS(std::size_t(0), cache.Size());
}

TEST(CountryCache, ZeroDisablesStorageAndAbsentAddressesAreNotKeys)
{
	CCountryCache noCapacity(0, 1000), noTTL(500, 0), cache(500, 1000);
	noCapacity.Remember(IP(1), "it", 0);
	noTTL.Remember(IP(1), "it", 0);
	cache.Remember(CNetworkAddress::Absent(), "it", 0);
	cache.Remember(CNetworkAddress::FromIPv4HostOrder(0), "it", 0);
	ASSERT_EQUALS(std::size_t(0), noCapacity.Size());
	ASSERT_EQUALS(std::size_t(0), noTTL.Size());
	ASSERT_EQUALS(std::size_t(0), cache.Size());
}

TEST(CountryCache, MappedIPv4SharesKeyButIPv6IsDistinct)
{
	CCountryCache cache(2, 1000);
	auto octets = CNetworkAddress::Octets{};
	octets[10] = octets[11] = 0xff;
	octets[12] = 192;
	octets[14] = 2;
	octets[15] = 1;
	const auto mapped = CNetworkAddress::IPv6FromOctets(octets);
	cache.Remember(mapped, "it", 0);
	ASSERT_EQUALS(wxString("it"), *cache.Lookup(IP(1), 1));
	octets[0] = 0x20;
	octets[1] = 1;
	const auto v6 = CNetworkAddress::IPv6FromOctets(octets);
	cache.Remember(v6, "de", 1);
	ASSERT_EQUALS(wxString("de"), *cache.Lookup(v6, 2));
	ASSERT_EQUALS(wxString("it"), *cache.Lookup(mapped, 2));
	cache.Erase(mapped);
	ASSERT_TRUE(cache.Lookup(IP(1), 3) == nullptr);
}

TEST(CountryCache, ActivityTracksClientsAcrossEvictionAndBothTransferDirections)
{
	CCountryCache cache(1, 1000);
	CCountryActivity activity;
	activity.Update(1, IP(1), true, cache);
	activity.Update(2, IP(1), true, cache);
	cache.Remember(IP(1), "it", 0);
	activity.Update(1, IP(1), false, cache);
	ASSERT_TRUE(cache.Lookup(IP(1), 1) != nullptr);
	cache.Remember(IP(2), "de", 1);
	cache.Remember(IP(1), "it", 2);
	// A client changing from two active directions to one remains active.
	activity.Update(2, IP(1), true, cache);
	ASSERT_TRUE(cache.Lookup(IP(1), 3) != nullptr);
	activity.Update(2, IP(1), false, cache);
	ASSERT_TRUE(cache.Lookup(IP(1), 3) == nullptr);
	activity.Update(2, IP(1), false, cache);
	ASSERT_EQUALS(std::size_t(0), activity.Size());
}

TEST(CountryCache, AddressChangeAndDatabaseClearPreserveAccurateActivity)
{
	CCountryCache cache(2, 1000);
	CCountryActivity activity;
	activity.Update(1, IP(1), true, cache);
	activity.Update(2, IP(1), true, cache);
	cache.Remember(IP(1), "it", 0);
	activity.Update(1, IP(2), true, cache);
	ASSERT_TRUE(cache.Lookup(IP(1), 1) != nullptr);
	cache.Clear();
	cache.Remember(IP(1), "us", 2);
	cache.Remember(IP(2), "de", 2);
	activity.Update(2, IP(1), false, cache);
	ASSERT_TRUE(cache.Lookup(IP(1), 3) == nullptr);
	ASSERT_TRUE(cache.Lookup(IP(2), 3) != nullptr);
	activity.Update(1, CNetworkAddress::Absent(), false, cache);
	ASSERT_EQUALS(std::size_t(0), cache.Size());
	ASSERT_EQUALS(std::size_t(0), activity.Size());
}

TEST(CountryCache, ChurnStaysBoundedAndExpiryIndexesRemainConsistent)
{
	CCountryCache cache(500, 1000);
	for (unsigned i = 1; i < 10000; ++i) {
		cache.Remember(IP(i), i % 2 ? "it" : "", i);
		ASSERT_TRUE(cache.Size() <= 500);
		if (i % 3 == 0) {
			cache.Erase(IP(i));
		}
	}
	cache.Prune(11000);
	ASSERT_EQUALS(std::size_t(0), cache.Size());
}

TEST(CountryCache, ConfigurationRejectsMalformedAndOverflowingValues)
{
	std::uint32_t value = 123;
	for (const auto invalid :
		{ "", "-1", "+1", "1.5", "3600s", " 500", "2147483648", "99999999999999999999" }) {
		ASSERT_FALSE(GeoIPCacheSettings::Parse(invalid, value));
		ASSERT_EQUALS(std::uint32_t(123), value);
	}
	ASSERT_TRUE(GeoIPCacheSettings::Parse("0", value));
	ASSERT_EQUALS(std::uint32_t(0), value);
	ASSERT_TRUE(GeoIPCacheSettings::Parse("2147483647", value));
	ASSERT_EQUALS(std::uint32_t(2147483647), value);
}

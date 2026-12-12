// Copyright (c) 2026 aMule Team
// SPDX-License-Identifier: GPL-2.0-or-later

#ifndef GEOIP_COUNTRY_CACHE_H
#define GEOIP_COUNTRY_CACHE_H

#include "../NetworkAddress.h"

#include <cstdint>
#include <iterator>
#include <list>
#include <unordered_map>
#include <utility>
#include <wx/string.h>

class CCountryCache
{
public:
	CCountryCache(std::size_t maximum, std::uint64_t ttlMs)
	: m_maximum(maximum)
	, m_ttlMs(ttlMs)
	{
	}
	CCountryCache(const CCountryCache &) = delete;
	CCountryCache &operator=(const CCountryCache &) = delete;

	bool Enabled() const { return m_maximum != 0 && m_ttlMs != 0; }

	const wxString *Lookup(const CNetworkAddress &address, std::uint64_t now)
	{
		const auto found = m_entries.find(address.Unmapped());
		if (found == m_entries.end()) {
			return nullptr;
		}
		if (Expired(found->second, now)) {
			EraseEntry(found);
			return nullptr;
		}
		m_lru.splice(m_lru.begin(), m_lru, found->second.lru);
		return &found->second.code;
	}

	void Remember(const CNetworkAddress &address, wxString code, std::uint64_t now)
	{
		const auto key = address.Unmapped();
		if (!Enabled() || key.IsAbsent() || key.IsUnspecified()) {
			return;
		}
		Erase(key);
		Prune(now);
		while (m_entries.size() >= m_maximum) {
			Erase(m_lru.back());
		}
		m_lru.push_front(key);
		m_expiry.push_back(key);
		m_entries.emplace(
			key, Entry{ std::move(code), now, m_lru.begin(), std::prev(m_expiry.end()) });
	}

	void Erase(const CNetworkAddress &address)
	{
		const auto found = m_entries.find(address.Unmapped());
		if (found != m_entries.end()) {
			EraseEntry(found);
		}
	}

	void Clear()
	{
		m_entries.clear();
		m_lru.clear();
		m_expiry.clear();
	}

	void Prune(std::uint64_t now)
	{
		// All entries have the same fixed TTL, so insertion order is also expiry order.
		while (!m_expiry.empty()) {
			const auto found = m_entries.find(m_expiry.front());
			if (!Expired(found->second, now)) {
				break;
			}
			EraseEntry(found);
		}
	}

	std::size_t Size() const { return m_entries.size(); }

private:
	using Order = std::list<CNetworkAddress>;
	struct Entry
	{
		wxString code;
		std::uint64_t resolved;
		Order::iterator lru;
		Order::iterator expiry;
	};
	using Entries = std::unordered_map<CNetworkAddress, Entry>;

	bool Expired(const Entry &entry, std::uint64_t now) const
	{
		return now >= entry.resolved && now - entry.resolved >= m_ttlMs;
	}

	void EraseEntry(Entries::iterator found)
	{
		m_lru.erase(found->second.lru);
		m_expiry.erase(found->second.expiry);
		m_entries.erase(found);
	}

	std::size_t m_maximum;
	std::uint64_t m_ttlMs;
	Entries m_entries;
	Order m_lru;
	Order m_expiry;
};

// Activity survives result eviction and database refresh. Only transferring clients are held.
class CCountryActivity
{
public:
	void Update(std::uint32_t client, const CNetworkAddress &address, bool active, CCountryCache &cache)
	{
		const auto key = address.Unmapped();
		const auto old = m_clients.find(client);
		if (old != m_clients.end()) {
			if (active && old->second == key) {
				return;
			}
			const auto count = m_counts.find(old->second);
			if (--count->second == 0) {
				cache.Erase(count->first);
				m_counts.erase(count);
			}
			m_clients.erase(old);
		}
		if (active && cache.Enabled() && key.IsPresent() && !key.IsUnspecified()) {
			m_clients.emplace(client, key);
			++m_counts[key];
		}
	}

	void Clear()
	{
		m_clients.clear();
		m_counts.clear();
	}

	std::size_t Size() const { return m_counts.size(); }

private:
	std::unordered_map<std::uint32_t, CNetworkAddress> m_clients;
	std::unordered_map<CNetworkAddress, std::size_t> m_counts;
};

#endif

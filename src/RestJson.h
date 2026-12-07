// Copyright (c) 2026 aMule Team
// SPDX-License-Identifier: GPL-2.0-or-later
// Tiny JSON helpers for the embedded REST API: an escaping writer that only ever emits valid
// UTF-8, and a strict reader for the flat request objects the API accepts. No dependencies.
#ifndef RESTJSON_H
#define RESTJSON_H

#include <cstdint>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace RestJson
{

// Length in bytes of the valid UTF-8 sequence starting at s[i], or 0 if it is not valid.
inline std::size_t Utf8SequenceLength(std::string_view s, std::size_t i)
{
	const unsigned char c = static_cast<unsigned char>(s[i]);
	auto cont = [&](std::size_t k) {
		return i + k < s.size() && (static_cast<unsigned char>(s[i + k]) & 0xC0) == 0x80;
	};
	if (c < 0x80) {
		return 1;
	}
	if (c >= 0xC2 && c <= 0xDF) {
		return cont(1) ? 2 : 0;
	}
	if (c >= 0xE0 && c <= 0xEF) {
		if (!cont(1) || !cont(2)) {
			return 0;
		}
		const unsigned char c1 = static_cast<unsigned char>(s[i + 1]);
		if (c == 0xE0 && c1 < 0xA0) { // overlong
			return 0;
		}
		if (c == 0xED && c1 >= 0xA0) { // surrogate
			return 0;
		}
		return 3;
	}
	if (c >= 0xF0 && c <= 0xF4) {
		if (!cont(1) || !cont(2) || !cont(3)) {
			return 0;
		}
		const unsigned char c1 = static_cast<unsigned char>(s[i + 1]);
		if ((c == 0xF0 && c1 < 0x90) || (c == 0xF4 && c1 >= 0x90)) {
			return 0;
		}
		return 4;
	}
	return 0;
}

inline bool IsValidUtf8(std::string_view s)
{
	for (std::size_t i = 0; i < s.size();) {
		const std::size_t n = Utf8SequenceLength(s, i);
		if (n == 0) {
			return false;
		}
		i += n;
	}
	return true;
}

// Appends a JSON string literal. Invalid UTF-8 bytes become U+FFFD, so the output is always valid.
inline void AppendString(std::string &out, std::string_view s)
{
	static const char hex[] = "0123456789abcdef";
	out.push_back('"');
	for (std::size_t i = 0; i < s.size();) {
		const std::size_t n = Utf8SequenceLength(s, i);
		if (n == 0) {
			out += "\xEF\xBF\xBD";
			++i;
			continue;
		}
		const unsigned char c = static_cast<unsigned char>(s[i]);
		if (n == 1) {
			switch (c) {
			case '"':
				out += "\\\"";
				break;
			case '\\':
				out += "\\\\";
				break;
			case '\n':
				out += "\\n";
				break;
			case '\r':
				out += "\\r";
				break;
			case '\t':
				out += "\\t";
				break;
			default:
				if (c < 0x20 || c == 0x7F) {
					out += "\\u00";
					out.push_back(hex[c >> 4]);
					out.push_back(hex[c & 15]);
				} else {
					out.push_back(static_cast<char>(c));
				}
			}
		} else {
			out.append(s.substr(i, n));
		}
		i += n;
	}
	out.push_back('"');
}

class Writer
{
public:
	void BeginObject() { Open('{'); }
	void EndObject() { Close('}'); }
	void BeginArray() { Open('['); }
	void EndArray() { Close(']'); }

	void Key(std::string_view key)
	{
		Separate();
		AppendString(m_out, key);
		m_out.push_back(':');
		m_comma = false;
	}
	void String(std::string_view v)
	{
		Separate();
		AppendString(m_out, v);
		m_comma = true;
	}
	void Uint(std::uint64_t v)
	{
		Separate();
		m_out += std::to_string(v);
		m_comma = true;
	}
	void Bool(bool v)
	{
		Separate();
		m_out += v ? "true" : "false";
		m_comma = true;
	}
	void Null()
	{
		Separate();
		m_out += "null";
		m_comma = true;
	}

	void Object(const Writer &object)
	{
		Separate();
		m_out += object.Str();
		m_comma = true;
	}

	void Field(std::string_view key, std::string_view v)
	{
		Key(key);
		String(v);
	}
	void Field(std::string_view key, std::uint64_t v)
	{
		Key(key);
		Uint(v);
	}
	void FieldBool(std::string_view key, bool v)
	{
		Key(key);
		Bool(v);
	}

	const std::string &Str() const { return m_out; }
	std::string Take() { return std::move(m_out); }

private:
	void Separate()
	{
		if (m_comma) {
			m_out.push_back(',');
		}
	}
	void Open(char c)
	{
		Separate();
		m_out.push_back(c);
		m_comma = false;
	}
	void Close(char c)
	{
		m_out.push_back(c);
		m_comma = true;
	}

	std::string m_out;
	bool m_comma = false;
};

struct Field
{
	enum Type
	{
		String,
		Number,
		Bool,
		Null
	};
	std::string key;
	Type type;
	std::string text; // decoded string, or the literal for the other types
};

// Reads one flat JSON object: string, number, true, false and null values only. Nested values,
// duplicate keys and trailing content are errors.
class FlatObjectReader
{
public:
	explicit FlatObjectReader(std::string_view text)
	: m_s(text)
	{
	}

	bool Read(std::vector<Field> &fields)
	{
		Ws();
		if (!Eat('{')) {
			return false;
		}
		Ws();
		if (Eat('}')) {
			Ws();
			return m_i == m_s.size();
		}
		for (;;) {
			Ws();
			Field f;
			if (!ReadString(f.key)) {
				return false;
			}
			for (const auto &other : fields) {
				if (other.key == f.key) {
					return false;
				}
			}
			Ws();
			if (!Eat(':')) {
				return false;
			}
			Ws();
			if (m_i < m_s.size() && m_s[m_i] == '"') {
				f.type = Field::String;
				if (!ReadString(f.text)) {
					return false;
				}
			} else if (!ReadLiteral(f)) {
				return false;
			}
			fields.push_back(std::move(f));
			Ws();
			if (Eat(',')) {
				continue;
			}
			if (!Eat('}')) {
				return false;
			}
			break;
		}
		Ws();
		return m_i == m_s.size();
	}

private:
	void Ws()
	{
		while (m_i < m_s.size() &&
			(m_s[m_i] == ' ' || m_s[m_i] == '\t' || m_s[m_i] == '\n' || m_s[m_i] == '\r')) {
			++m_i;
		}
	}
	bool Eat(char c)
	{
		if (m_i < m_s.size() && m_s[m_i] == c) {
			++m_i;
			return true;
		}
		return false;
	}
	bool ReadLiteral(Field &f)
	{
		const std::size_t start = m_i;
		while (m_i < m_s.size()) {
			const char c = m_s[m_i];
			if ((c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
				c == '+' || c == '-' || c == '.') {
				++m_i;
			} else {
				break;
			}
		}
		f.text = std::string(m_s.substr(start, m_i - start));
		if (f.text == "true" || f.text == "false") {
			f.type = Field::Bool;
		} else if (f.text == "null") {
			f.type = Field::Null;
		} else if (!f.text.empty() && (f.text[0] == '-' || (f.text[0] >= '0' && f.text[0] <= '9'))) {
			f.type = Field::Number;
		} else {
			return false;
		}
		return true;
	}
	bool Hex4(std::uint32_t &out)
	{
		if (m_i + 4 > m_s.size()) {
			return false;
		}
		out = 0;
		for (int k = 0; k < 4; ++k) {
			const char c = m_s[m_i++];
			out <<= 4;
			if (c >= '0' && c <= '9') {
				out |= static_cast<std::uint32_t>(c - '0');
			} else if (c >= 'a' && c <= 'f') {
				out |= static_cast<std::uint32_t>(c - 'a' + 10);
			} else if (c >= 'A' && c <= 'F') {
				out |= static_cast<std::uint32_t>(c - 'A' + 10);
			} else {
				return false;
			}
		}
		return true;
	}
	static void AppendCodePoint(std::string &out, std::uint32_t cp)
	{
		if (cp < 0x80) {
			out.push_back(static_cast<char>(cp));
		} else if (cp < 0x800) {
			out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
			out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
		} else if (cp < 0x10000) {
			out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
			out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
			out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
		} else {
			out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
			out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
			out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
			out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
		}
	}
	bool ReadString(std::string &out)
	{
		if (!Eat('"')) {
			return false;
		}
		while (m_i < m_s.size()) {
			const char c = m_s[m_i++];
			if (c == '"') {
				return true;
			}
			if (static_cast<unsigned char>(c) < 0x20) {
				return false;
			}
			if (c != '\\') {
				out.push_back(c);
				continue;
			}
			if (m_i >= m_s.size()) {
				return false;
			}
			const char e = m_s[m_i++];
			switch (e) {
			case '"':
			case '\\':
			case '/':
				out.push_back(e);
				break;
			case 'b':
				out.push_back('\b');
				break;
			case 'f':
				out.push_back('\f');
				break;
			case 'n':
				out.push_back('\n');
				break;
			case 'r':
				out.push_back('\r');
				break;
			case 't':
				out.push_back('\t');
				break;
			case 'u': {
				std::uint32_t cp;
				if (!Hex4(cp)) {
					return false;
				}
				if (cp >= 0xD800 && cp < 0xDC00) {
					std::uint32_t low;
					if (!Eat('\\') || !Eat('u') || !Hex4(low) || low < 0xDC00 ||
						low > 0xDFFF) {
						return false;
					}
					cp = 0x10000 + ((cp - 0xD800) << 10) + (low - 0xDC00);
				} else if (cp >= 0xDC00 && cp <= 0xDFFF) {
					return false;
				}
				AppendCodePoint(out, cp);
				break;
			}
			default:
				return false;
			}
		}
		return false;
	}

	std::string_view m_s;
	std::size_t m_i = 0;
};

// Non-negative decimal integer without sign, fraction, exponent or leading zeros.
inline bool ParseUint(std::string_view text, std::uint64_t max, std::uint64_t &value)
{
	if (text.empty() || text.size() > 20 || (text.size() > 1 && text[0] == '0')) {
		return false;
	}
	std::uint64_t v = 0;
	for (const char c : text) {
		if (c < '0' || c > '9') {
			return false;
		}
		const std::uint64_t digit = static_cast<std::uint64_t>(c - '0');
		if (v > (UINT64_MAX - digit) / 10) {
			return false;
		}
		v = v * 10 + digit;
	}
	if (v > max) {
		return false;
	}
	value = v;
	return true;
}

} // namespace RestJson

#endif // RESTJSON_H

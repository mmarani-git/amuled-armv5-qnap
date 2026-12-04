#define CRYPTOPP_ENABLE_NAMESPACE_WEAK 1
#include "md4.h"

#include <cstring>
#include <cstdio>
#include <unistd.h>

int main()
{
	static const unsigned char expected[] = {
		0xa4, 0x48, 0x01, 0x7a, 0xaf, 0x21, 0xd8, 0x52,
		0x5f, 0xc1, 0x0a, 0xe8, 0x7a, 0xa6, 0x72, 0x9d
	};
	unsigned char digest[CryptoPP::Weak::MD4::DIGESTSIZE];
	alarm(10);
	CryptoPP::Weak::MD4 hash;
	hash.CalculateDigest(digest, reinterpret_cast<const unsigned char*>("abc"), 3);
	if (std::memcmp(digest, expected, sizeof(expected)) != 0) {
		std::fputs("Crypto++ MD4 probe failed\n", stderr);
		return 1;
	}
	std::puts("Crypto++ MD4 probe OK");
	return 0;
}

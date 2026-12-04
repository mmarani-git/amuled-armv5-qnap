#include <openssl/evp.h>
#include <openssl/rand.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

int main(void)
{
	static const unsigned char expected[] = {
		0xba, 0x78, 0x16, 0xbf, 0x8f, 0x01, 0xcf, 0xea,
		0x41, 0x41, 0x40, 0xde, 0x5d, 0xae, 0x22, 0x23,
		0xb0, 0x03, 0x61, 0xa3, 0x96, 0x17, 0x7a, 0x9c,
		0xb4, 0x10, 0xff, 0x61, 0xf2, 0x00, 0x15, 0xad
	};
	unsigned char digest[EVP_MAX_MD_SIZE], random_byte;
	unsigned int len = 0;
	alarm(10);
	if (!EVP_Digest("abc", 3, digest, &len, EVP_sha256(), NULL) ||
		len != sizeof(expected) || memcmp(digest, expected, sizeof(expected)) != 0 ||
		RAND_bytes(&random_byte, sizeof(random_byte)) != 1) {
		fputs("OpenSSL probe failed\n", stderr);
		return 1;
	}
	puts("OpenSSL SHA-256 and random probe OK");
	return 0;
}

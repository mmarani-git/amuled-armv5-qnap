#include <curl/curl.h>
#include <stdlib.h>
#include <stdio.h>

static size_t discard_body(char *data, size_t size, size_t count, void *user_data)
{
	(void)data;
	(void)user_data;
	return size * count;
}

int main(int argc, char **argv)
{
	if (argc != 2) {
		fputs("Usage: curl-tls-probe URL\n", stderr);
		return 2;
	}

	CURL *curl = curl_easy_init();
	if (!curl) {
		fputs("curl_easy_init failed\n", stderr);
		return 1;
	}

	curl_easy_setopt(curl, CURLOPT_URL, argv[1]);
	curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, discard_body);
	curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT_MS, 3000L);
	curl_easy_setopt(curl, CURLOPT_TIMEOUT_MS, 5000L);
	const char *caBundle = getenv("AMULE_CURL_CA_BUNDLE");
	const char *caPath = getenv("AMULE_CURL_CA_PATH");
	if (caBundle && *caBundle)
		curl_easy_setopt(curl, CURLOPT_CAINFO, caBundle);
	if (caPath && *caPath)
		curl_easy_setopt(curl, CURLOPT_CAPATH, caPath);
	const CURLcode result = curl_easy_perform(curl);
	fprintf(stderr, "TLS request: %s\n", curl_easy_strerror(result));
	curl_easy_cleanup(curl);
	curl_global_cleanup();
	return result == CURLE_OK ? 0 : 1;
}

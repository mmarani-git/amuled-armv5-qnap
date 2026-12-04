#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <unistd.h>

static uint64_t count;

static void *increment(void *unused)
{
	unsigned int i;
	(void)unused;
	for (i = 0; i < 1000; ++i) {
		__atomic_fetch_add(&count, 1, __ATOMIC_SEQ_CST);
	}
	return NULL;
}

int main(void)
{
	pthread_t thread;
	alarm(10);
	if (pthread_create(&thread, NULL, increment, NULL) != 0) {
		return 1;
	}
	increment(NULL);
	if (pthread_join(thread, NULL) != 0 || __atomic_load_n(&count, __ATOMIC_SEQ_CST) != 2000) {
		return 1;
	}
	puts("ARMv5 64-bit atomic probe OK");
	return 0;
}

#include <iostream>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <unistd.h>

int main()
{
	// This probe must be short-lived even if thread initialization hangs.
	alarm(10);
	std::mutex mutex;
	std::string value;
	std::thread worker([&] {
		std::lock_guard<std::mutex> lock(mutex);
		value = "QNAP C++17 thread and exception probe OK";
	});
	worker.join();
	try {
		throw std::runtime_error(value);
	} catch (const std::exception& error) {
		std::cout << error.what() << std::endl;
	}
	return value.empty() ? 1 : 0;
}

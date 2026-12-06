// Copyright (c) 2026 aMule Team
// SPDX-License-Identifier: GPL-2.0-or-later
// Access to the daemon's Asio service-thread pool for code outside LibSocketAsio.cpp.
// Separate from LibSocket.h, which deliberately exposes no Boost types.
#ifndef ASIOCONTEXTACCESS_H
#define ASIOCONTEXTACCESS_H

#include <boost/asio/io_context.hpp>

// The context used for listeners. Valid for the lifetime of the process, but only
// run while a CAsioService exists; release handlers before the pool is torn down.
boost::asio::io_context &AsioListenerContext();

// The next context in round-robin order, to spread connections over the service threads.
boost::asio::io_context &AsioNextContext();

#endif // ASIOCONTEXTACCESS_H

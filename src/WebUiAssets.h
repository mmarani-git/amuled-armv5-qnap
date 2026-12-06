// Copyright (c) 2026 aMule Team
// SPDX-License-Identifier: GPL-2.0-or-later
// Table of the web UI files embedded in amuled; the definitions are generated at build time
// from webui/ by scripts/embed-webui.py.
#ifndef WEBUIASSETS_H
#define WEBUIASSETS_H

namespace WebUi
{
struct Asset
{
	const char *path;          // relative, '/'-separated, e.g. "views/search.js"
	const char *mime;          // Content-Type value
	unsigned size;             // uncompressed size
	unsigned gzipSize;         // size of the gzip data
	const char *etag;          // quoted hex of the content hash of the uncompressed bytes
	const unsigned char *gzip; // gzip data in read-only memory
};

extern const Asset kAssets[];
extern const unsigned kAssetCount;
extern const char kVersion[]; // hash over all paths and content hashes
} // namespace WebUi

#endif // WEBUIASSETS_H

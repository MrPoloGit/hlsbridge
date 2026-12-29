// SPDX-License-Identifier: MIT
#pragma once
#include <hls_directio.h>
#include <hls_stream.h>
#include <hls_top.h>

constexpr int LENGTH = 64, BLOCKS = 5, PARTS = 3;

HLS_TOP_AUTORESTART(reader, hls::m_axi_buf<int, hls::ap_none<size_t> > parts,
                    hls::stream<int>& out);

# Known differences and issues

What is left to do by hand, what is not supported, and what differs from the original. How to use the tool: [converting.md](converting.md).

**How this was checked:** C tests with g++, and stand-ins for the tools' own headers. What each vendor's tool has seen is in the last section.

## Left to do by hand

`HAND_WORK.txt` has up to four lists: "To do by hand", "To check" (lost settings that can change what the hardware does), "For the design around it", and "Nothing to do" (lost settings for speed or area).

| Code | "To do by hand" |
| --- | --- |
| 71 of AMD's introductory examples | Nothing that the results need. 7 on Altera and 1 on Catapult still get a list, see below |
| Intel's tutorials | Nothing for Vitis, SmartHLS and Altera. 9 for Catapult: map a pointer to an AXI4 master |
| Four Vitis Vision filters | Nothing for Altera. For the others the depth of one stream, `XFCVDEPTH` in `xf_structs.hpp` |

Notes for AMD's examples that need no work:

- **"SYCL kernels have no static variables", for arrays of streams** (4 `merge_split` examples and `mixed_control_and_data_driven`): the streams are pipes
  already. The note is about a copy of the function that nothing calls.
- **FIFO depths in `simple_data_driven`** (Altera and Catapult): the streams belong to the test.
- **Global variable `T0` in `using_maxi_buf`** (Altera): only the test uses it.

What can end up there:

| Tool | Case |
| --- | --- |
| All | A stream's depth or type that depends on a template argument (`hls::stream<T, DEPTH>` as a class member) |
| All | A pointer without `depth`: the C test then copies one element |
| All, from SmartHLS | `>>` on a longer expression such as `(a + b) >> 2`, or on a name that is declared with two widths, if the value is a signed `ap_int` below zero |
| Catapult | Pointers for which hlsbridge finds no AXI4 port; FIFO depths that are not a number; `INLINE off` where no block can be made |
| Altera | A dataflow region that gets a class with streams in a way that the converter does not know; more than calls in an unrolled loop that starts tasks; several calls that start tasks of their own |
| Altera | `hls::task` in a function that ends, if that function has more in it than streams and calls, or if the top function uses one of the same ports; a task that uses memory outside |
| Altera | Global variables or static variables that several kernels share, or that cannot become a `device_global` |

"For the design around it" is wiring, not code: tie a base address to 0 or a start signal to 1 (SmartHLS), and connect AXI4 masters and registers (Catapult).

## Pragmas

| Vitis pragma | Other tools |
| --- | --- |
| `PIPELINE`, `UNROLL`, `DATAFLOW`, `INLINE`, `ARRAY_PARTITION`, `AGGREGATE`, `STREAM`, `INTERFACE`, `DEPENDENCE`, `LOOP_TRIPCOUNT` | Converted; [pragmas.md](pragmas.md) has the exceptions |
| `ARRAY_RESHAPE` | A word width on Catapult where that fits; else listed as lost |
| `BIND_STORAGE` | A memory type on Altera; else listed as lost |
| `LATENCY`, `LOOP_FLATTEN`, `LOOP_MERGE`, `ALLOCATION`, `BIND_OP`, `EXPRESSION_BALANCE`, `FUNCTION_INSTANTIATE`, `OCCURRENCE`, `PERFORMANCE`, `STABLE`, `RESET`, `CACHE`, `ALIAS`, `ARRAY_STENCIL`, `ARRAY_MAP`, `DISAGGREGATE`, `PROTOCOL`, `SHARED` | Listed as lost. Vitis keeps them |
| Any other | An error |

**`RESET`, `PROTOCOL`, `STABLE` and `ALIAS` can change what the hardware does, not only its speed.** `HAND_WORK.txt` lists them under "To check".

## Not supported

These stop with an error, or do not compile.

| From | Not supported |
| --- | --- |
| Vitis | `hls::autorestart` without end on a plain function; `ap_float_acc`, and `ap_float` with more than 26 bits beside the exponent (except `ap_float<64, 11>`) |
| Vitis | `hls::burst_maxi`: requests in one function and their data in another; writes with a byte mask; `read_request_unaligned`. `hls::write_lock`: `return`, `break`, `continue` or `goto` while it is held |
| Vitis | `hls_dds.h`, `hls_vrf_fft.h`, `hls_versal_ldpc.h` and AMD's other cores; `hls_print.h`, `hls_array_partition.h` |
| Vitis | `sub_mul_*` DSP intrinsics: AMD's documentation is unclear about the operand that is subtracted |
| Vitis | Hilbert FIR filters, `maximize_dynamic_range`, advanced channel sequences |
| Vitis | `valid` of `hls::ap_hs`, for other tools than Vitis |
| Vitis | `hls::axis_user` with other channels than user and last |
| Vitis | More than 16 settings of macros that pragmas depend on; `#pragma HLS if` in constructors, virtual functions, functions that return `auto`, and member functions defined outside their class |
| Altera | A kernel that writes a pointer into a pipe (the host may), or that takes one from a pipe with a read that does not wait |
| SmartHLS | Threads, barriers, mutexes, `DataSeries`, the vision and DSP libraries |
| Catapult | Its Tcl settings (ports, FIFO depths, arrays), `available()`, `ac_complex`, `ac_float`, `ac_std_float`, `ac_ieee_float`, `ac_sync`, `ac_shared`, `ac_array`, `ac_window` |

Pointers passed between functions of the same name may stay plain pointers; `HAND_WORK.txt` then names them.

**Classes that hold streams, for Altera.** Altera's pipes are types, not objects. So a class template with `hls::stream` members, such as Vitis Vision's
`Mat`, gets one more template argument, and each object its own type. Functions that differ only in the item type of a stream then need C++20.

## Results that differ

| Where | Difference | Reason |
| --- | --- | --- |
| FFT, blocks for which AMD's core reports an overflow | Some values | Not looked into further; the core itself marks such a block as bad |
| FFT, native `float` with 16 or more samples a beat | Last bits | The order of the additions differs |
| FFT, `double` | Not compared | |
| `ap_fixed` on Catapult and Altera | Printed in another format in 2 of AMD's examples | The values pass the examples' own checks |
| Signed dividend narrower than an unsigned divisor | -1 / 905 is 0 on Catapult and Altera, -14 with AMD's open headers | AMD's open headers divide wrongly |
| `sizeof` of unsigned numbers with 32, 64, 128 or 512 bits on Catapult and Altera | 4 bytes more | `ac_int` keeps them that way. `memcpy` to another type breaks |
| `sqrt_fixed`, `sin_fixed` and others of `ac_fixed_math.hpp`, read from Altera code | Last bits can differ | Computed with `float` |

FIR inputs and outputs must have the whole-byte widths that AMD's core asks for; anything else is a compile error.

Vitis code with FIR, FFT or DSP intrinsics uses AMD's own cores again if it is converted to Vitis and AMD's headers are installed.

**FIR has no known difference:** 14 filters (several channels, fractional rates, six ways to round) give the same bits as AMD's own model of the core.

**Apart from the lines above, the FFT has none either:** 60 configurations with three sets of random input each, and native `float` with 2, 4 and 8 samples
a beat, give the same bits as AMD's model.

## Tasks, channels and bursts

Vitis keeps `hls::task`, split and merge channels, streams of blocks and `hls::burst_maxi` as they are. For the other tools:

| Vitis | Becomes | Difference |
| --- | --- | --- |
| `hls::task` | A function with an endless loop: a block on Catapult, `hls::thread` on SmartHLS, a kernel on Altera | SmartHLS cannot co-simulate threads that never end. Start the block around them only once |
| `split::round_robin`, `merge::round_robin` | Streams and such a function | None in the order |
| `split::load_balance` | The same | Gives each output an element in turn, also when one is full. `HAND_WORK.txt` says so |
| `merge::load_balance` | The same; it takes what is there | The order can differ, as it can in Vitis |
| `stream_of_blocks` | A stream whose elements are whole arrays | Blocks are copied, not shared: more memory, and wide streams |
| `HLS_TOP_TASK`, `HLS_TOP_AUTORESTART` started with -1 | A top function with one such task, also for Vitis | On Altera it reads plain numbers only once, when it starts |
| `HLS_TOP_AUTORESTART`, `hls::autorestart` with a count | A plain top function; the C test calls it that often | The design around it has to start the block again |
| `hls::ap_hs`, `ap_ack`, `ap_vld` | A stream, with wires in both directions | The ports differ. Vitis keeps the original |
| `hls::ap_none` | A stream | Each read takes a new value. The wire in Vitis can be read again, or miss a value. Vitis keeps the original |
| `hls::m_axi_buf` | A pointer to the memory, and a stream of places in it, also for Vitis | Each `read_offset()` takes a new place. The original reads a register, which may change at any time |
| `burst_maxi` | A pointer, and a list of the requests | The tool decides on the bursts. At most 16 requests may wait at a time |

- **In the C test, one task runs at a time** (`hls_tasks.h`), so results do not depend on chance. If all of them wait, the test stops with "read from an
  empty stream".
- **On Altera, nothing tells the test that a kernel still computes.** If no data moves for 0.2 s, a stream counts as empty. `HLS_TASKS_QUIET_MS` changes
  that time.
- **No vendor's tool but Vitis has seen the converted form.**

## Speed and structure that differ

- Clock and II are not kept.
- A comment at the end of a pragma's line is dropped.
- Some loops get much slower on Altera. In a library of 11 kernels, Intel's compiler needed about 3 cycles a round where Vitis needs 1, and 23 to 358 in
  loops that read, change and write the same memory or floating-point value.
- The DSP header does the arithmetic of a DSP block, but does not force the tool to use one.
- The FFT header does not start a block while another one runs.

## Reading Vitis code: AMD's examples

The 71 projects with an `hls_config.cfg` are read, and their C tests pass on all four tools. In `using_maxi_buf` two threads print, so the order of its
lines and its times change from run to run.

21 more projects have a settings file with another name:

| Projects | Result |
| --- | --- |
| `using_directio_hs_in_tasks`, `using_directio_none_in_tasks` | Pass on all four tools |
| `using_axilite_with_directio` | Passes on SmartHLS, Catapult and Altera. **Its C test fails as Vitis code:** the stand-in for `hls::ap_none` keeps only the last value, and with AMD's own headers the test crashes. The cause of the crash is not known |
| `directio/ap_hs` | Passes on Vitis. The others stop with an error: `valid` |
| Five for the FFT, one FIR filter, three filters from DSP intrinsics | Compared separately on SmartHLS, Catapult and Altera, see [converting.md](converting.md#amds-libraries) |
| `array_partition_lib_simple`, `using_maxi_in_tasks`, `unaligned_burst_rgb`, `using_ap_float_accumulator`, two for the Versal FFT, two for LDPC | Not read: the headers and functions under [Not supported](#not-supported) |

16 projects have only a Tcl script. They were not tried.

**`simple_data_driven` (AMD)** crashes when its original program ends, inside AMD's own headers and after the test is done. For the comparison the original
was ended right after its test.

Of Vitis Vision, only box, Gaussian, erosion and threshold were tried, on all four tools: one setting each, one 128 x 128 image, compared by checksum. The library's own tests need
OpenCV and were not run.

## Reading Altera code: Intel's tutorials

75 of the 77 programs (2025.0.0) pass on Vitis, SmartHLS, Catapult and Altera. The other two:

| Program | Reason |
| --- | --- |
| `printf` | Runs, but checks nothing |
| `fpga_compile`, part 1 | Plain C++ without a kernel: nothing to convert |

- **`use_library`** uses the C model of its Verilog part. The Verilog itself is not connected.
- **Pointers through a pipe** become byte addresses: the host writes the place in the memory, and the kernel adds it to a pointer argument.

**In the C test, one kernel runs at a time** (`hls_turns.h`): each goes on until it ends or waits for data. So a kernel can work while the test
writes and reads, and kernels can need each other in turn. A pipe holds 4,096 values there, or more if nothing else goes on, so the C test does not show
deadlocks from pipes that are too short. If a kernel waits for data that never comes, the test stops with "deadlock". On Altera that takes about 10 s.

Kernel code keeps only the `#if` branches that the given `-D` macros choose.

## Reading SmartHLS and Catapult code

Only the common part of each dialect, tried with six small designs of our own.

## Faults in others' code

- **`systolic_fir_using_complex` (AMD):** can report errors although the filter is right. Its test computes the expected values from memory that it
  never set, so the outcome depends on the compiler's settings.
- **AMD's C simulation of `hls::FIR`:** mixes up the ways to round, because the numbers of the HLS names differ from those of the core's model. For example,
  `convergent_to_even` is 6 in one and 4 in the other. `hls_ip_fir.h` goes by the names.

## Not checked in the vendor's tools

| Tool | Seen by the tool | Not seen |
| --- | --- | --- |
| Vitis 2026.2 | The 52 AMD examples that an earlier version of hlsbridge read. 38 more functions, all accepted: code read from Altera (17), FIR, FFT and DSP (7), Vitis Vision (4), tasks, channels, bursts and `m_axi_buf` (9), a class with a stream (1) | The pragma forms that depend on macros or template arguments |
| SmartHLS | Nothing | Everything |
| Catapult | Nothing; `directives.tcl` was never run | Everything. AXI4 ports are the greatest risk |
| Altera | Intel oneAPI 2025.0 compiled a library of 11 kernels to Verilog, in an earlier version of hlsbridge | HLS IP Gen, Quartus, and all of the newer parts |

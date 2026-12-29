# Converting code between HLS tools

`src/hlsbridge.py` turns code into the generic dialect of [pragmas.md](pragmas.md) first, and into any of the tools'
dialects from there:

```
Vitis or Vivado HLS, SmartHLS, Catapult, Altera -> generic -> Vitis, SmartHLS, Catapult, Altera
```

Most of this page is about Vitis code. For the others see [below](#reading-smarthls-catapult-and-generic-code).

```bash
src/hlsbridge.py --from vitis --config design/hls_config.cfg --target altera --out build-altera
src/hlsbridge.py --from vitis --top fir --target generic --out build-generic fir.cpp fir_test.cpp
```

`--config` takes the files, top functions, flags and directives from a Vitis HLS project. `--tcl` takes the
`set_directive_*` commands of an older script. `-I` and `-D` are the compiler's.
A file with `main` is taken as the C test.

It needs Clang's Python bindings (`python3-clang`), because it follows the code's structure instead of its layout.
Vitis itself is not needed.

## What you get

- **The sources and the C test**, converted. Comments and names stay. Compile the test to check the result.
- **`hls_types.h`** (also `hls_kernel.h` for Altera and `hls_axi.h` for Catapult), which gives `ap_int`, `ap_fixed`, `ap_axiu`, `hls::vector` and `hls::` math on every tool.
  `hls::stream` becomes `channel`. Compile with the define of the tool: `HLSBRIDGE_TARGET_VITIS`, `_SMARTHLS`, `_CATAPULT` or `_ALTERA`; none for `generic`.
- **`HAND_WORK.txt`**, only if something was left out. "To do by hand" lists what you have to finish. "To check" lists lost
  settings that can change what the hardware does. "For the
  design around it" lists ports that work but differ from the original's: read it before you connect the block. "Nothing to do"
  lists settings for speed or area that have no place in the new tool; results do not depend on them.
- **`directives.tcl`**, only for Catapult: ports, FIFO depths, registers and word widths; see below. Not tried in Catapult.
- **`config.tcl`**, only for SmartHLS, if the block runs without a host.
- **`design_altera.cpp`**, only for Altera; see below.

Results stay the same. Speed does not: check the II and the clock again with the new tool.

## What Vitis does without being told

- `PIPELINE` without `II` takes the best interval that keeps the clock. Asking for `II=1` instead can halve the clock.
- It unrolls every loop inside a pipelined one. The reader writes that down as `hls_unroll yes`.
- It pipelines innermost loops that have no pragma. That is not written down.

## Altera

Ports and streams are types there, and dataflow is program structure. `design_altera.cpp` therefore has:

- a pipe for each stream
- one kernel for each call of a dataflow function that has streams, or one for the whole function
- tasks inside a kernel (`task_sequence`), if a function further inside has streams of its own; see below
- a function with the original's name that copies the memory, starts the kernels and moves the streams, so that
  the original C test runs the kernels

Compile it instead of the design's own sources. Also converted:

- Arrays of streams become arrays of pipes. A kernel picks the pipe while it runs.
- A loop between the calls becomes a kernel. Calls that share a local array run one after the other in one kernel.
- `assert` on the arguments moves to the host function; `cout` and `printf` only run in the C test.
- Memory sizes come from `depth`, or else from the array that the C test passes.

- An argument that is a struct with streams is taken apart into pipes and memory; the kernel gets a struct with the same members.
- `empty()` on a pipe takes the next value and keeps it. On a chip the answer depends on when data arrives, so code that uses
  it as "the input has ended" is only right if everything is there before the kernel starts. `HAND_WORK.txt` names these ports.

- Pointers get a memory interface for each `bundle`, as wide as their elements. With the shared 64-bit interface that is the default,
  loops that write need about 30 cycles a round.
- An II is not written: Altera's attribute is a demand, and the compiler stops if it cannot reach it. By itself it looks for the best one.

### What has been checked

HLS IP Gen itself has not run. Its predecessor with the same compiler, Intel oneAPI 2025.0 (the last with FPGA support), has:

| Check | Code | Result |
| --- | --- | --- |
| C tests on a small stand-in for SYCL (`tests/altera/`): kernels are threads, pipes have their real capacity | 71 of AMD's examples, the 11 kernels of an LLM library at five sizes | Pass |
| Intel's FPGA emulator | The 11 kernels, smallest size | Same results, except the last digit of `exp` in two kernels |
| Intel's hardware compiler, to Verilog, for Agilex 7 | The 11 kernels, smallest size | All compile |
| Quartus, timing, a real chip | | Not done |

Some loops are slower there than in Vitis. For example, a loop that
reads its stream in three places takes about 3 cycles a round instead of 1.

Compile with `-fp-model=precise -ffp-contract=off` to get the original's results: `icpx` uses fast arithmetic by default.

### Streams inside a kernel

A kernel cannot start another one. If a function that it calls is a dataflow function with streams, its calls become tasks, except
one, and each stream a pipe:

```cpp
struct k_s_id;
hls_port<hls_pipe<k_s_id, line_t, 64>> k_s;                    // channel<line_t> k_s, depth 64
auto task_0_code = [=]() mutable { read_pages(k_ptr, k_s); };  // the call read_pages(k_ptr, k_s)
hls_task<decltype(task_0_code)> task_0;
task_0.async(task_0_code);                                     // the function waits for its tasks at its end
```

Three rules of Intel's compiler decide the rest. The emulator and the open SYCL compiler accept code that breaks them.

- **On-chip memory belongs to one kernel or task.** A task that gets a pointer to its caller's array silently becomes a port to memory
  outside. So the call that changes most arrays stays in the kernel, and the others get a copy over a pipe (`hls_send`,
  `hls_receive`), and send it back if they change it. Calls that change the same array run one after the other.
- **Only a kernel can start tasks.** A call that starts tasks itself stays in the kernel.
- **Only one kernel or task can read a pipe.** Without arrays, the call that reads the caller's stream stays in the kernel.

An unrolled loop of calls gets one task per round (`hls_parallel`).

### Static variables

SYCL kernels have no static variables. The converter keeps their values in a `device_global`, on-chip memory that lasts from
one run to the next:

```cpp
static int total = 5;                                                     // Vitis
struct total_id; auto &total = hls_static<total_id, int, (5)>::get();     // Altera
```

- First values need C++20 (`-std=c++20`).
- The value lasts as long as the design stays loaded. Loading another design onto the FPGA resets it.
- Global variables that only the kernel uses are treated the same way.
- Static pointers too, if no argument is memory. Otherwise the address could be wrong in the next run.
- Pragmas on such a variable, such as `ARRAY_PARTITION`, go to `HAND_WORK.txt`.
- Other first values, such as those of `ap_*` types or classes with constructors, are set by the kernel's first run. That takes a few cycles.

Left for you, and listed there: other static pointers, and global variables that code outside the kernel uses too.

## Catapult's ports

Nothing here has been in Catapult, which has no free version. The C tests run through these ports.

| Vitis | Catapult |
| --- | --- |
| Stream | `ccs_ioport.ccs_in_wait`, `ccs_out_wait` |
| Pointer with `m_axi` | An AXI4 master: the block fetches its data itself, as in the original |
| `s_axilite` arguments, start and result | An AXI4-Lite register block with the addresses of Vitis HLS, so its drivers fit |
| Scalar without registers | `ccs_ioport.ccs_in`: plain wires |

For a top function `f`, the design is `f_axi`. A function `f` with the original's arguments runs it for the C test, and is not
synthesized.

- **AXI4:** each channel (`p_ar`, `p_r`, `p_aw`, `p_w`, `p_b`) is a stream of wires. `hls_axi.h` lists the signals that never change,
  such as the burst type; connect those outside.
- **A port for each block:** functions that run side by side and use the same pointer get their own masters (`p_ar`, `p_1_ar`), since a
  channel has one writer. Join them with an interconnect.
- **Bursts:** loops that use the next element in each round, and `memcpy`, become bursts of up to 64 beats that never cross 4 KB. Any
  other access waits for memory each time, which is slow. In the generic form, a hint before a loop makes it a burst:
  `#pragma hlsbridge burst port=p start=<index> count=<elements>`. The C test stops if the loop does something else.
- **Registers:** no interrupt and no automatic restart. A pointer without registers has its address on wires, `p_at`.
- **Not replaced:** pointers to rows of a two-dimensional array, copies of a pointer in another variable, and structs with `ap_*`
  members. That memory stays inside the block (`amba.ccs_axi4_slave_mem`), and `HAND_WORK.txt` says why. In AMD's examples: 8
  pointers in 5 projects.

## SmartHLS

- Depths of an array of FIFOs are set with `setDepth` after the declaration.
- A block without a host needs its `start` signal tied to 1. `config.tcl` does that for the co-simulation only.

## Verilog blocks

A Vitis project can replace a function by Verilog and give a C model of it (`syn.blackbox.file`). The converted code uses the C
model. The Verilog is copied along.

## How far it gets

Tried on AMD's [introductory examples](https://github.com/Xilinx/Vitis-HLS-Introductory-Examples) (commit `77743d2`),
the 71 projects with an `hls_config.cfg`. The others are in [known_issues.md](known_issues.md#reading-vitis-code-amds-examples):

| | Projects |
| --- | --- |
| Read | 71 |
| Same output as the original: Vitis, SmartHLS | 71 |
| Catapult | 71; 2 of them print numbers in another format |
| Altera, on the stand-in | 71, also with those 2 |
| Altera, accepted by the open SYCL compiler | 52, in an earlier version |
| Points left "to do by hand" | None that the results need. 8 lists have notes about test code or finished work: [known_issues.md](known_issues.md#left-to-do-by-hand). Ports that differ are listed (see Catapult's ports) |

In `using_maxi_buf` two threads print: the order of its lines and its times change from run to run.

52 of the first 53 also went through Vitis 2026.2, original and converted (xc7a35t, project directives removed from the converted one):

| Clock, latency, LUTs, FFs, BRAM and DSPs | Projects |
| --- | --- |
| Identical | 48 |
| Same speed, other size | 2: 6 % fewer LUTs, and 2 % more, where a `do` loop became a `for` loop |
| Neither can be built: they need UltraRAM, which this part does not have | 2 |

## Code in the generic form

`--root` without `--from` converts a whole tree that is written in the generic form: headers in `modules/`, top functions in `tops/`,
`-I` for the headers that set its sizes.

## A whole library

`tests/test_library.py` converts a library of 11 LLM kernels in Vitis HLS, which is not part of this repository. For Altera, Catapult
and SmartHLS nothing is left to do by hand, and the library's own test passes at five sizes. Vitis code comes back unchanged, except that an `#if` with pragmas
may be split into several with the same condition.

If the C test's arrays are shorter than `depth`, compile `design_altera.cpp` with `HLS_RUN_IN_PLACE`: the kernels then use the
test's own memory instead of a copy of `depth` elements.

## Reading SmartHLS, Catapult and generic code

`--from smarthls`, `catapult` or `generic` first translates the text to Vitis code, which the Vitis reader then takes. This knows the
common part of each dialect, not all of it. What it does not know is an error, so nothing is lost silently, except as listed here.

- **SmartHLS:** pragmas for functions, loops, memories and interfaces; `hls::FIFO`, `ap_int` and `ap_fixpt`. `>>`
  shifts zeros into a negative number there; variables with a known width keep that, other shifts are listed "to do by hand". No threads.
- **Catapult:** the `hls_*` pragmas, `ac_channel`, `ac_int`, `ac_fixed` and `slc`. Arrays, ports and FIFO depths are set in Catapult's Tcl,
  which is **not read**: add those pragmas afterwards. A function with `static` channels becomes a dataflow region.
- **Altera:** see [the next section](#reading-altera-code).
- **hlsbridge's own output** can be read again, except code for Altera, and code for Catapult with AXI4 ports or registers.

`tests/test_forms.py` checks this with six small designs. Larger designs have been tried only for Altera.

## Reading Altera code

`--from altera` reads SYCL kernels with `ext::intel` or `ext::altera` names. Give it the files that start the kernels. The output has

- **`kernels.cpp`**: a top function `<kernel>_top` for each `single_task`, with what it needs from the other files. Pipes become streams
  that it gets as arguments. Pointers and accessors become `m_axi` ports, other captured values and members become registers, or plain wires with a
  streaming interface. An endless loop becomes a block that starts again by itself; its variables keep their values.
- **The original files as the C test**, in which each kernel calls its top function. `hls_sycl.h` stands in for SYCL there. One kernel
  runs at a time, until it ends or waits for data, so tests that answer a running kernel work too. It does not show deadlocks from pipes that are too short.

| SYCL | Vitis |
| --- | --- |
| `initiation_interval`, `disable_loop_pipelining` | `PIPELINE II=`, `PIPELINE off` |
| `#pragma unroll`, `loop_coalesce`, `ivdep` without a distance | `UNROLL`, `LOOP_FLATTEN`, `DEPENDENCE` |
| `fpga_register`, `numbanks`, `fpga_memory("...")` | `ARRAY_PARTITION`, `BIND_STORAGE` |
| `fpga_reg(x)`, `lsu::load`, `lsu::store` | Plain access |
| `fpga_loop_fuse`, `task_sequence` | `LOOP_MERGE`; plain calls in a `DATAFLOW` region |
| `device_global` | An array argument with `s_axilite` |
| `PipeArray`, `UnrolledLoop`, `SubmitComputeUnits` | One stream for each pipe, one top function for each unit |
| Autorun kernels | A block that starts again by itself |
| `math_dsp_control`, latency control | Plain code |
| Other attributes for speed or area | Listed in `HAND_WORK.txt` |

A pointer that the host sends through a pipe becomes a byte address, which the kernel adds to a pointer argument. A kernel that writes a pointer into a pipe
is an error. Kernel code keeps only the `#if` branches that the given `-D` macros choose.

Tried with the 77 programs of [Intel's FPGA tutorials](https://github.com/oneapi-src/oneAPI-samples/tree/2025.0.0/DirectProgramming/C%2B%2BSYCL_FPGA)
(2025.0.0). Their own checks run as the C test, with a stand-in for SYCL:

| | Vitis | SmartHLS | Catapult | Altera |
| --- | --- | --- | --- | --- |
| Converted and passes | 75 | 75 | 75 | 75 |
| Runs, but checks nothing (`printf`) | 1 | 1 | 1 | 1 |
| Has no kernel (`fpga_compile`, part 1) | 1 | 1 | 1 | 1 |

`use_library` uses the C model of its Verilog part. More: [known_issues.md](known_issues.md#reading-altera-code-intels-tutorials).

## Pragmas that depend on something

- **Macros:** where `_Pragma`, or a pragma in an `#if`, depends on a macro, the design is converted once for each setting, and the results are put
  together with `#if`. That works for up to 16 settings; `-D` fixes a macro and leaves fewer. Code that no setting selects is left out and
  listed. Code may ask for its tool with `HLSBRIDGE_TARGET_ALTERA` and the like: the generic form keeps both sides.
- **Template arguments:** `#pragma HLS if` becomes one copy of the function for each case, picked with `std::enable_if`. Vitis code keeps the pragma. Constructors,
  virtual functions, functions that return `auto`, and member functions defined outside their class are errors.

## AMD's libraries

`hls::FIR`, `hls::fft` and the DSP intrinsics keep their names. Vitis uses AMD's own; for the other tools a header beside the output does the work:

| Header | Does | Does not |
| --- | --- | --- |
| `hls_ip_fir.h` | Single-rate, interpolating, decimating and interpolated filters, fractional rates, several channels and sets of coefficients. Same bits as AMD's model in 14 filters | Hilbert filters, `maximize_dynamic_range`, advanced channel sequences: these do not compile |
| `hls_ip_fft.h` | Fixed point (scaled, unscaled, block floating point), `float` and `double`; arrays, streams, several samples a beat. Same bits as AMD's model in 60 configurations | Start a block while another one runs |
| `hls_ip_dsp.h` | `mul_add` and its relatives, `cascade`, and `dspcplx` | `sub_mul_*`: AMD's documentation is unclear about the operand that is subtracted. Force a DSP block |

Compared with the reference results in AMD's examples, as C tests:

| Examples | Difference |
| --- | --- |
| FIR decimator; three filters from DSP intrinsics | None |
| FFT, fixed point and `float` (5) | None |

One of the filters (`systolic_fir_using_complex`) can report errors: its test computes the expected values from memory that it never set.

A library in source form, such as [Vitis Vision](https://github.com/Xilinx/Vitis_Libraries/tree/main/vision), is converted with the design:

```bash
src/hlsbridge.py --from vitis --library Vitis_Libraries/vision/L1/include --top blur --target smarthls --out build blur.cpp blur_test.cpp
```

`--library` works like `-I`, but the headers that the design includes from there are converted too, into a folder of the library's name beside the
design. Add that folder to the include path. The library's licence also holds for the converted copy.

Four Vitis Vision filters (box, Gaussian, erosion, threshold) give the same image as the original after conversion to each tool.

**Classes with streams, for Altera:** pipes are types there, so a class template that holds streams gets one more template argument, and each object its own type
(`src/hlsobjects.py`). Compile such code as C++20.

## Not supported

What is left to do by hand, what is not supported, and every known difference: [known_issues.md](known_issues.md).

# Pragmas

The generic form is C++ with pragmas that belong to no FPGA vendor. hlsbridge reads Vitis code into it
([converting.md](converting.md)) and writes each vendor's dialect from it. Code can also be written in it directly.
This page explains each pragma and what it becomes.

| Tool | `--target` | Converts |
| --- | --- | --- |
| AMD Vitis HLS, Vivado IP flow | `vitis` | Everything |
| Microchip SmartHLS | `smarthls` | Everything |
| Siemens Catapult | `catapult` | Everything. Ports, memories and FIFOs go to `directives.tcl` |
| Altera HLS IP Gen (formerly Intel) | `altera` | Everything. `tops/` become SYCL kernels |

The converted code of all four passes its C tests. The Vitis code has been through its vendor's tool. For Altera, the kernels have been through the predecessor of HLS IP Gen, to Verilog but not to a chip: [converting.md](converting.md#what-has-been-checked).

```bash
src/hlsbridge.py --root my_code --target smarthls --out build-smarthls/src
src/hlsbridge.py --root my_code --target altera -I my_params --out build-altera/src
```

Altera and Catapult need Clang's Python bindings (`python3-clang`). Without them, `--simple` converts the pragmas and lists ports, kernels and pipes in `HAND_WORK.txt`.

The converter writes a copy; never edit it. It stops on an unknown pragma, a missing argument or a raw `#pragma HLS`. What a tool cannot express is listed with file and line in `HAND_WORK.txt` beside the copy.

## Two kinds

- **`#pragma hls_*`** is the dialect of [HLSLibs](https://hlslibs.org) and the Algorithmic C tools. It goes directly before the loop label or function it applies to.
- **`#pragma hlsbridge ...`** covers what that dialect leaves to tool scripts: ports, memories and dataflow. It stays where it is written, at the top of a function or loop body, or after the variable it names.

A compiler that knows neither ignores both, so the same files build as ordinary C++ for tests on a PC.

## What each one means

| Pragma | Tells the tool to |
| --- | --- |
| `hls_pipeline_init_interval N` | Start a loop iteration every N cycles (the II) |
| `hls_unroll yes`, `hls_unroll N` | Build all iterations, or N of them, side by side |
| `hls_design top` | Make this function the kernel |
| `hls_design inline` | Dissolve this function into its caller |
| `hlsbridge dataflow` | Run the functions called here at the same time, connected by streams |
| `hlsbridge partition var=x dim=D` | Split an array into registers along dimension D (0: all), so every element can be used in one cycle |
| `hlsbridge aggregate var=x` | Store a struct as one wide memory word |
| `hlsbridge stream var=x depth=N` | Give a stream room for N elements |
| `hlsbridge tripcount min=A max=B` | Assume these loop counts in reports; no hardware changes |
| `hlsbridge no_inter_dep var=x` | Trust that iterations do not depend on each other through `x`. If that is false, the hardware is wrong |
| `hlsbridge interface m_axi port=p bundle=b depth=N` | Make a pointer an AXI memory port; `depth` is for co-simulation. With `offset=off` it has no address register and starts at address 0 |
| `hlsbridge burst port=p start=I count=N` | Before a loop: it reads or writes N elements of `p` in a row, from index I. Only for Catapult; the other tools find bursts themselves |
| `hlsbridge interface control port=p` | Make an argument a control register |
| `hlsbridge interface stream port=p` | Make an argument an AXI stream |
| `hlsbridge interface none port=return` | Start by itself after reset and again after each run, without control registers |

Code that was [read from Vitis](converting.md) can also have these:

| Pragma | Vitis | Other tools |
| --- | --- | --- |
| `hlsbridge partition ... type=cyclic factor=N` (or `block`) | `ARRAY_PARTITION type=cyclic factor=N` | SmartHLS the same; Altera `numbanks(N)` for `cyclic`; else listed as a lost speed setting |
| `hlsbridge reshape var=x dim=D`, also with `type` and `factor` | `ARRAY_RESHAPE` | Catapult `-WORD_WIDTH` where that fits; else listed as a lost speed setting |
| `hlsbridge storage var=x type=T impl=I` | `BIND_STORAGE` | Altera `fpga_memory("BLOCK_RAM")` or `"MLAB"`; else listed as a lost speed setting |
| `hlsbridge noinline` | `INLINE off` | SmartHLS `function noinline`; Altera nothing; Catapult `hls_design ccore` |
| `hlsbridge vitis TEXT` | `#pragma HLS TEXT`, such as `LATENCY max=3` | Listed in `HAND_WORK.txt` as a lost speed setting. `RESET`, `PROTOCOL`, `STABLE` and `ALIAS` are listed under "To check" |
| `hlsbridge vitis_extra TEXT` | Added to the pragma before it. `auto_ii` after a pipeline: `PIPELINE` without `II` | The same |
| `hlsbridge interface fifo port=p` | `INTERFACE ap_fifo` | A stream argument needs nothing |
| `hlsbridge interface memory port=p` | `INTERFACE ap_memory` | SmartHLS `type(memory)`; Catapult by hand |
| `hlsbridge interface wire port=p protocol=P` | `INTERFACE ap_P` | By hand if `P` has a handshake |

## AMD: Vitis HLS and Vivado

```bash
src/hlsbridge.py --root my_code --target vitis --out build-vitis/src                      # Vitis kernels
src/hlsbridge.py --root my_code --target vitis --flow vivado_ip --out build-vivado/src    # IP for a Vivado design
```

Both flows use the same compiler and pragmas. `vivado_ip` puts every memory port on one AXI master, for boards with one memory channel. Ports with `offset=off` keep their own.

| Generic | Vitis: `#pragma HLS ...` |
| --- | --- |
| `hls_pipeline_init_interval N` | `PIPELINE II=N`, moved inside the loop |
| `hls_unroll yes`, `hls_unroll N` | `UNROLL`, `UNROLL factor=N`, moved inside the loop |
| `hls_design top` | Removed; the config file names the top function |
| `hls_design inline` | `INLINE`, moved inside the function |
| `hlsbridge dataflow` | `DATAFLOW` |
| `hlsbridge partition var=x dim=D` | `ARRAY_PARTITION variable=x type=complete dim=D` |
| `hlsbridge aggregate var=x` | `AGGREGATE variable=x` |
| `hlsbridge stream var=x depth=N` | `STREAM variable=x depth=N` |
| `hlsbridge tripcount min=A max=B` | `LOOP_TRIPCOUNT min=A max=B` |
| `hlsbridge no_inter_dep var=x` | `DEPENDENCE variable=x type=inter dependent=false` |
| `hlsbridge interface m_axi port=p bundle=b depth=N` | `INTERFACE m_axi port=p offset=slave bundle=b depth=N`, or `offset=off` |
| `hlsbridge interface control port=p` | `INTERFACE s_axilite port=p bundle=control` |
| `hlsbridge interface stream port=p` | `INTERFACE axis port=p` |
| `hlsbridge interface none port=return` | `INTERFACE ap_ctrl_none port=return` |

The main difference is position: Vitis wants loop pragmas inside the loop body. For example,

```cpp
#pragma hls_pipeline_init_interval 1
copy_loop:
    for (int i = 0; i < n; i++) {
#pragma hlsbridge tripcount min = 4 max = 1024
        out_s.write(in_s.read());
    }
```

becomes

```cpp
copy_loop:
    for (int i = 0; i < n; i++) {
        #pragma HLS PIPELINE II=1
#pragma HLS LOOP_TRIPCOUNT min=4 max=1024
        out_s.write(in_s.read());
    }
```

AMD documents every pragma in
[UG1399](https://docs.amd.com/r/en-US/ug1399-vitis-hls/HLS-Pragmas-and-Directives).

## Microchip SmartHLS

For PolarFire. Loop pragmas go before the loop, memory pragmas before the variable.

| Generic | SmartHLS: `#pragma HLS ...` |
| --- | --- |
| `hls_pipeline_init_interval N` | `loop pipeline II(N)` |
| `hls_unroll yes`, `hls_unroll N` | `loop unroll`, `loop unroll factor(N)` |
| `hls_design top`, `hls_design inline` | `function top`, `function inline`, inside the function |
| `hlsbridge dataflow` | `function dataflow` |
| `hlsbridge partition var=x dim=D` | `memory partition variable(x) type(complete) dim(D)` |
| `hlsbridge aggregate var=x` | `memory impl variable(x) pack(bit)` |
| `hlsbridge stream var=x depth=N` | No pragma: the FIFO is declared as `x(N)`. Arrays get `x[i].setDepth(N)` in a loop |
| `hlsbridge tripcount min=A max=B` | `loop bounds lower(A) upper(B)` |
| `hlsbridge no_inter_dep var=x` | `loop dependence variable(x) type(inter) dependent(false)` * |
| `hlsbridge interface m_axi port=p` | `interface argument(p) type(axi_initiator) ptr_addr_interface(axi_target)`; bundles do not exist |
| `hlsbridge interface control port=p` | `interface argument(p) type(axi_target)`; for `return`, `interface control type(axi_target)` |
| `hlsbridge interface stream port=p` | No pragma: an `hls::FIFO` argument is a stream port |
| `offset=off`, `hlsbridge interface none port=return` | For you, in the design around it: tie the base address to 0 and the start signal to 1. `config.tcl` does the second for the co-simulation |

\* Used in Microchip's examples but missing from the 2023.2 manual.

Two differences matter when you write generic code:

- `>>` on a negative `ap_int` shifts in zeros, not the sign. (Code read from SmartHLS: [known_issues.md](known_issues.md#left-to-do-by-hand).) Only shift unsigned values right. The stand-in for the tests refuses to compile a signed right shift.
- There is no `sqrtf`, only `sqrt`.

Sources: [pragmas manual](https://microchiptech.github.io/fpga-hls-docs/2023.2/pragmas.html), [user guide](https://microchiptech.github.io/fpga-hls-docs/2023.2/userguide.html), [examples](https://github.com/MicrochipTech/fpga-hls-examples).

## Siemens Catapult

The `hls_*` pragmas stay as they are. The converter also:

- puts `#pragma hls_design` before every function called from a dataflow region, so each is a block *
- makes the channels between those blocks `static` *

Everything else is a Tcl directive with a path that depends on your project, so the converter writes `directives.tcl`. With `--simple`, `HAND_WORK.txt` lists what to set:

| Generic | Directive |
| --- | --- |
| `hlsbridge partition var=x dim=0` | `-MAP_TO_MODULE {[Register]}` on `x:rsc` * |
| `hlsbridge partition`, one dimension; `hlsbridge aggregate` | `-WORD_WIDTH <bits>` on `x` |
| `hlsbridge stream var=x depth=N` | `-FIFO_DEPTH N` on `x:cns` * |
| `hlsbridge interface m_axi`, `control` | AXI4 masters and an AXI4-Lite register block: [Catapult's ports](converting.md#catapults-ports) |
| `hlsbridge no_inter_dep var=x` | Only needed if the loop misses its II |
| `hlsbridge tripcount` | Nothing; it only affects reports |

\* From general knowledge of the tool, not checked against its manual, which is not public.

Source: the HLSLibs examples, such as [ac_dsp](https://github.com/hlslibs/ac_dsp) and [matchlib_toolkit](https://github.com/hlslibs/matchlib_toolkit).

## Altera (Intel)

There have been three tools:

- **Intel HLS Compiler** (`i++`): discontinued.
- **oneAPI FPGA support:** SYCL. [Dropped from the compiler in 2025.1](https://www.intel.com/content/www/us/en/developer/tools/oneapi/fpga-download.html).
- **HLS IP Gen:** Altera's own SYCL tool and the target of the converter. It still uses the `intel::` attributes.

| Generic | SYCL | Intel HLS Compiler, for reference |
| --- | --- | --- |
| `hls_pipeline_init_interval N` | Nothing: the attribute is a demand, and the tool finds the best II itself | `#pragma ii N` |
| `hls_unroll yes`, `hls_unroll N` | `#pragma unroll`, `#pragma unroll N` | The same |
| `hls_design inline` | Nothing; calls in a kernel are inlined | Nothing |
| `hlsbridge partition var=x dim=0` | `[[intel::fpga_register]]` | `hls_register` |
| `hlsbridge partition`, another dimension | `[[intel::fpga_memory]]`, and a note in `HAND_WORK.txt` | The same |
| `hlsbridge partition`, last dimension | `[[intel::fpga_memory, intel::numbanks(N), intel::bankwidth(B)]]` | `hls_numbanks(N)`, `hls_bankwidth(B)` |
| `hlsbridge aggregate var=x` | `[[intel::fpga_memory, intel::numbanks(1)]]` | `hls_bankwidth(B)` |
| `hlsbridge tripcount min=A max=B` | `[[intel::loop_count_min(A), intel::loop_count_max(B)]]` | Nothing |
| `hlsbridge no_inter_dep var=x` | `[[intel::ivdep(x)]]`, and `fpga_memory` instead of `fpga_register` for `x` | `#pragma ivdep array(x)` |
| `channel<T>&` parameter | `auto&&`, so that it takes a pipe | `ihc::stream_in`, `ihc::stream_out` |
| `hlsbridge dataflow`, `hlsbridge stream` | A task for each call but one (`task_sequence`), pipes between them | Tasks and streams |
| `hls_design top`, `hlsbridge interface` | The kernel's arguments | `component`, `ihc::mm_host` |

Ports and streams are types there and dataflow is program structure. So the converter also writes `design_altera.cpp`, with a kernel for each function in `tops/`: [converting.md](converting.md). Its sizes are fixed when it is written, so convert again if they change.

Sources: [Altera's samples](https://github.com/altera-fpga/hls-samples),
[attribute reference](https://github.com/intel/llvm/blob/nightly-2024-06-01/clang/include/clang/Basic/AttrDocs.td),
Intel HLS Compiler [loop pragmas](https://www.intel.com/content/www/us/en/docs/programmable/683349/23-4/pro-edition-loop-pragmas.html)
and [memory attributes](https://intel.com/content/www/us/en/docs/programmable/683349/22-4/pro-edition-component-memory-attributes.html).

## Types

For code that was read from Vitis, `hls_types.h` gives the `ap_*` types on every tool. For a tree that is written in the generic form,
a header `modules/config.h` of its own picks them:

| Generic | Host, Catapult | Vitis | SmartHLS | Altera |
| --- | --- | --- | --- | --- |
| `uint<N>`, `sint<N>` | `ac_int` | `ap_uint`, `ap_int` | `hls::ap_uint`, `hls::ap_int` | `ac_int` |
| `channel<T>` | `ac_channel` | `hls::stream` | `hls::FIFO` | Pipes |

The converted code needs a define: `HLSBRIDGE_TARGET_VITIS`, `HLSBRIDGE_TARGET_SMARTHLS` or `HLSBRIDGE_TARGET_ALTERA`. Catapult needs none.

## Adding a tool

1. Add a subclass of `Dialect` to `src/hlsbridge.py`: `open_body` places loop and function pragmas, `in_place` handles `#pragma hlsbridge` lines, and `note` records what is left to do by hand.
2. Add a branch for its integer, stream and math types to `src/include/hls_types.h`.
3. Add its flags to `FLAGS` in `tests/test_convert.py`, and tests to `tests/test_pragmas.py`. If its headers are not public, add stand-ins like `tests/smarthls/`.
4. Fill in its table here.

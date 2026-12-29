# hlsbridge

A lightweight command-line converter between different C/C++ HLS versions.

It reads HLS code written for one vendor's tool and writes it for another. A generic form of C++ with neutral
pragmas sits in the middle, so each vendor needs one reader and one writer, not one for every pair.

| Tool | `--from` | `--target` | Checked with |
| --- | --- | --- | --- |
| AMD Vitis HLS | `vitis` | `vitis` | Vitis 2026.2 |
| AMD Vivado HLS (old pragma names, Tcl directives) | `vitis`, with `--tcl` | | C tests |
| Microchip SmartHLS | `smarthls` | `smarthls` | C tests |
| Siemens Catapult | `catapult`, without Tcl settings | `catapult` | C tests |
| Altera HLS IP Gen (SYCL) | `altera` | `altera` | Its predecessor, Intel oneAPI 2025.0, to Verilog |
| The generic form | `generic` | `generic` | C tests |

71 of AMD's introductory examples pass their own C tests after conversion to each of the four tools; of 21 more, most need parts that
are [not supported](docs/known_issues.md#reading-vitis-code-amds-examples) or were compared separately. SmartHLS and Catapult
themselves have not seen any converted code yet. Six
small designs, written by hand in every form that it reads, are converted to every tool and through chains of tools.
Speed and size are not kept: check the clock and the II with the new tool.

## Use

```bash
git submodule update --init
sudo apt install python3-clang

src/hlsbridge.py --from vitis --config design/hls_config.cfg --target altera --out build-altera
src/hlsbridge.py --from vitis --top fir --target generic --out build-generic fir.cpp fir_test.cpp
src/hlsbridge.py --from smarthls --target vitis --out build-vitis design.cpp design_test.cpp
```

It needs Python 3.11 or later, but no FPGA tools. What a tool cannot express goes to `HAND_WORK.txt` beside the output.

## Test

```bash
make -j2 test
```

## Documentation

| Page | Covers |
| --- | --- |
| [Converting](docs/converting.md) | What you get for each tool, how far it gets, what is not supported |
| [Known issues](docs/known_issues.md) | Every known difference from the original, and what does not work |
| [Pragmas](docs/pragmas.md) | The generic form, and what each pragma becomes |

## Layout

| Path | Holds |
| --- | --- |
| `src/include/` | The headers that hlsbridge copies beside converted code |
| `src/hlsbridge.py` | The command, and the writers for each tool |
| `src/hlsread.py` | Reads Vitis code, with Clang |
| `src/hlsprepare.py`, `src/hlscases.py` | `_Pragma`, pragmas that depend on macros or on template arguments |
| `src/hlsvendor.py` | Reads SmartHLS, Catapult and generic code |
| `src/hlssycl.py` | Rewrites SYCL forms such as `task_sequence` before Clang reads them |
| `src/hlstasks.py`, `src/include/hls_tasks*.h` | `hls::task`, split and merge channels, streams of blocks, `hls::burst_maxi`, `hls::m_axi_buf` |
| `src/hlsaltera.py`, `src/include/hls_sycl.h`, `src/include/hls_turns.h` | Reads SYCL kernels for Altera; runs their C tests without SYCL |
| `src/hlskernel.py`, `src/include/hls_kernel.h` | SYCL kernels, pipes and tasks for Altera |
| `src/hlsobjects.py` | Classes that hold streams, for Altera |
| `src/hlsaxi.py`, `src/include/hls_axi.h` | AXI4 ports and registers for Catapult |
| `src/include/hls_types.h` | `ap_*` types and streams on every tool |
| `src/include/hls_ip*.h` | AMD's FIR, FFT, DSP intrinsics and `ap_float` on every tool |
| `tests/forms/` | Six designs in six forms each, for `test_forms.py` |
| `tests/settings/`, `tests/cores/`, `tests/tasks/`, `tests/sycl/` | Designs for `test_prepare.py`, `test_cores.py`, `test_tasks.py` and `test_sycl.py` |
| `tests/` | Other tests, stand-ins for SYCL and SmartHLS |
| `third_party/` | Submodules, unmodified: [ac_types](https://github.com/hlslibs/ac_types), [ap_types](https://github.com/Xilinx/HLS_arbitrary_Precision_Types) (both Apache-2.0) |

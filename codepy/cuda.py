"""Convenience interface for using CodePy with CUDA"""

from collections.abc import Iterable
from dataclasses import replace
from types import ModuleType
from typing import Any

import cgen

from codepy.bpl import BoostPythonModule
from codepy.toolchain import NVCCToolchain, Toolchain


class CudaModule:
    def __init__(self,
                 boost_module: BoostPythonModule,
                 name: str = "module") -> None:
        """*boost_module* is a codepy.BoostPythonModule containing host code
        which calls CUDA code.
        Current limitations of nvcc preclude compiling anything which
        references Boost by nvcc, so the code needs to be split in two pieces:
        a BoostPythonModule compiled by the host C++ compiler, as well as CUDA
        code which is compiled by nvcc.  This module allows the construction of
        CUDA code to be compiled by nvcc, as well as bridges between the CUDA
        code and the BoostPythonModule.
        """
        self.name: str = name

        self.preamble: list[cgen.Generable] = []
        self.body: list[cgen.Generable] = []
        self.boost_module: BoostPythonModule = boost_module
        self.boost_module.add_to_preamble([cgen.Include("cuda.h")])

    def add_to_preamble(self, pa: Iterable[cgen.Generable]) -> None:
        self.preamble.extend(pa)

    def add_to_module(self, body: Iterable[cgen.Generable]) -> None:
        """Add the :class:`cgen.Generable` instances in the iterable
        *body* to the body of the module *self*.
        """
        self.body.extend(body)

    def add_function(self, func: cgen.FunctionBody) -> None:
        """Add a function to be exposed to code in the BoostPythonModule.
        *func* is expected to be a :class:`cgen.FunctionBody`.
        Additionally, *func* must be a host callable function,
        not a CUDA __global__ entrypoint.
        """
        self.boost_module.add_to_preamble([func.fdecl])
        self.body.append(func)

    def generate(self) -> cgen.Module:
        """Generate (i.e. yield) the source code of the
        module line-by-line.
        """
        body: list[cgen.Generable] = []
        body += [*self.preamble, cgen.Line(), *self.body]
        return cgen.Module(body)

    def compile(self,
                host_toolchain: Toolchain,
                nvcc_toolchain: NVCCToolchain,
                host_kwargs: dict[str, Any] | None = None,
                nvcc_kwargs: dict[str, Any] | None = None,
                **kwargs: Any) -> ModuleType:
        """Return the extension module generated from the code described
        by *self*. If necessary, build the code using *toolchain* with
        :func:`codepy.jit.extension_from_string`. Any keyword arguments
        accept by that latter function may be passed in *kwargs*.
        """
        if host_kwargs is None:
            host_kwargs = {}

        if nvcc_kwargs is None:
            nvcc_kwargs = {}

        from codepy.libraries import add_boost_python, add_cuda

        host_toolchain = replace(host_toolchain)
        add_boost_python(host_toolchain)
        add_cuda(host_toolchain)

        nvcc_toolchain = replace(nvcc_toolchain)
        add_cuda(nvcc_toolchain)

        host_code = "{}\n".format(self.boost_module.generate())
        device_code = "{}\n".format(self.generate())

        from codepy.jit import compile_from_string, link_extension

        local_host_kwargs = kwargs.copy()
        local_host_kwargs.update(host_kwargs)
        local_nvcc_kwargs = kwargs.copy()
        local_nvcc_kwargs.update(nvcc_kwargs)

        # Don't compile shared objects, just normal objects
        # (on some platforms, they're different)
        host_checksum, _host_mod_name, host_object, host_compiled = \
                compile_from_string(
                        host_toolchain, self.boost_module.name, host_code,
                        object=True, **local_host_kwargs)
        device_checksum, _device_mod_name, device_object, device_compiled = \
                compile_from_string(
                        nvcc_toolchain, "gpu", device_code, source_name="gpu.cu",
                        object=True, **local_nvcc_kwargs)
        # The name of the shared lib depends on the hex checksums of both
        # host and device code to prevent accidentally returned a cached
        # module with wrong linkage
        mod_name = f"codepy.temp.{host_checksum}.{device_checksum}.module"

        if host_compiled or device_compiled:
            return link_extension(host_toolchain,
                                  [host_object, device_object],
                                  mod_name, **kwargs)
        else:
            import os.path

            ext = getattr(host_toolchain, "so_ext", ".so")
            destination_base, _ = os.path.split(host_object)
            module_path = os.path.join(destination_base, f"{mod_name}{ext}")

            from codepy.tools import load_dynamic

            try:
                return load_dynamic(mod_name, module_path)
            except Exception:  # ruff:ignore[catch-exception-or-base-exception]
                return link_extension(host_toolchain,
                                      [host_object, device_object],
                                      mod_name, **kwargs)

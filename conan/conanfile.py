import json
import os
import re
import shutil

from conan import ConanFile
from conan.tools.apple import is_apple_os
from conan.tools.build import check_min_cppstd
from conan.tools.cmake import CMake, CMakeToolchain, cmake_layout
from conan.tools.files import copy, load, rmdir, save
from conan.tools.scm import Git

required_conan_version = ">=2.1"


class AbseilConan(ConanFile):
    name = "abseil"
    version = "20250512.1.1"
    description = "Abseil Common Libraries (C++) from Google"
    topics = ("algorithm", "container", "google", "common", "utility")
    homepage = "https://github.com/abseil/abseil-cpp"
    url = "https://github.com/conan-io/conan-center-index"
    license = "Apache-2.0"
    exports = "LICENSE"

    package_type = "library"
    settings = "os", "arch", "compiler", "build_type"
    options = {
        "shared": [True, False],
        "fPIC": [True, False],
    }
    default_options = {
        "shared": False,
        "fPIC": True,
    }
    short_paths = True
    extension_properties = {"compatibility_cppstd": False}

    def export_sources(self):
        repository_root = os.path.join(self.recipe_folder, "..")
        # Tracked build inputs exclude generated build trees and local checkout state.
        index_entries = Git(self, folder=repository_root).run(
            "ls-files --cached -s -z -- CMakeLists.txt CMake absl LICENSE"
        )
        for entry in filter(None, index_entries.split("\0")):
            metadata, path = entry.split("\t", 1)
            if metadata.startswith("160000 "):
                continue
            destination = os.path.join(self.export_sources_folder, path)
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            shutil.copy2(os.path.join(repository_root, path), destination, follow_symlinks=False)

    def config_options(self):
        if self.settings.os == "Windows":
            del self.options.fPIC

    def configure(self):
        self.settings.compiler.cppstd = (
            "gnu17" if "gnu17" in self.settings.compiler.cppstd.possible_values() else "17"
        )
        if self.options.shared:
            self.options.rm_safe("fPIC")

    def validate(self):
        check_min_cppstd(self, 17)

    def layout(self):
        cmake_layout(self)

    def generate(self):
        toolchain = CMakeToolchain(self)
        toolchain.cache_variables["ABSL_ENABLE_INSTALL"] = True
        toolchain.cache_variables["ABSL_PROPAGATE_CXX_STD"] = True
        toolchain.cache_variables["BUILD_TESTING"] = False
        if (
            self.settings.os == "Windows"
            and self.settings.compiler in ["msvc", "clang"]
            and self.settings.get_safe("compiler.runtime")
        ):
            runtime = str(self.settings.compiler.runtime)
            toolchain.cache_variables["ABSL_MSVC_STATIC_RUNTIME"] = runtime == "static"
        toolchain.generate()

    def build(self):
        cmake = CMake(self)
        cmake.configure()
        cmake.build()

    def package(self):
        copy(
            self, "LICENSE", src=self.source_folder,
            dst=os.path.join(self.package_folder, "licenses"),
        )
        cmake = CMake(self)
        cmake.install()
        rmdir(self, os.path.join(self.package_folder, "lib", "pkgconfig"))

        # Read the installed target graph before removing native CMake package metadata.
        cmake_folder = os.path.join(self.package_folder, "lib", "cmake")
        absl_targets_file = os.path.join(cmake_folder, "absl", "abslTargets.cmake")
        components = self._load_components_from_cmake_target_file(absl_targets_file)
        rmdir(self, cmake_folder)
        save(self, self._components_helper_filepath, json.dumps(components, indent=4))

    def _load_components_from_cmake_target_file(self, absl_target_file_path):
        components = {}
        target_content = load(self, absl_target_file_path)
        # MSys2 installations can contain Windows line endings.
        target_content = target_content.replace("\r\n", "\n")
        cmake_functions = re.findall(
            r"(?P<func>add_library|set_target_properties)"
            r"[\n|\s]*\([\n|\s]*(?P<args>[^)]*)\)",
            target_content,
        )
        for function_name, function_arguments in cmake_functions:
            arguments = re.split(r"[\s|\n]+", function_arguments, maxsplit=2)
            imported_target_name = arguments[0]
            target_name = imported_target_name.replace("absl::", "")
            library_name = "absl_" + target_name
            component = components.setdefault(library_name, {"cmake_target": target_name})

            if function_name == "add_library":
                imported_target_type = arguments[1]
                if imported_target_type in ["STATIC", "SHARED"]:
                    component["libs"] = (
                        [library_name] if target_name != "abseil_dll" else ["abseil_dll"]
                    )
                continue

            target_properties = re.findall(
                r"(?P<property>INTERFACE_COMPILE_DEFINITIONS|INTERFACE_INCLUDE_DIRECTORIES|"
                r"INTERFACE_LINK_LIBRARIES)[\n|\s]+(?P<values>.+)",
                arguments[2],
            )
            for property_type, property_values in target_properties:
                values = property_values.replace('"', "").split(";")
                if property_type == "INTERFACE_LINK_LIBRARIES":
                    for dependency in values:
                        if dependency.startswith("absl::"):
                            component.setdefault("requires", []).append(
                                dependency.replace("absl::", "absl_")
                            )
                            continue
                        if self.settings.os in ["Linux", "FreeBSD"]:
                            if dependency == "Threads::Threads":
                                component.setdefault("system_libs", []).append("pthread")
                            elif "-lm" in dependency:
                                component.setdefault("system_libs", []).append("m")
                            elif "-lrt" in dependency:
                                component.setdefault("system_libs", []).append("rt")
                        elif self.settings.os == "Windows":
                            for system_library in ["bcrypt", "advapi32", "dbghelp"]:
                                if system_library in dependency:
                                    component.setdefault("system_libs", []).append(system_library)
                        elif is_apple_os(self):
                            for framework in ["CoreFoundation"]:
                                if framework in dependency:
                                    component.setdefault("frameworks", []).append(framework)
                elif property_type == "INTERFACE_COMPILE_DEFINITIONS":
                    for definition in values:
                        if definition == r"\$<\$<PLATFORM_ID:AIX>:_LINUX_SOURCE_COMPAT>":
                            if self.settings.os == "AIX":
                                component.setdefault("defines", []).append("_LINUX_SOURCE_COMPAT")
                        else:
                            component.setdefault("defines", []).append(definition)
        return components

    @property
    def _components_helper_filepath(self):
        return os.path.join(self.package_folder, "lib", "components.json")

    def package_info(self):
        self.cpp_info.set_property("cmake_file_name", "absl")
        components = json.loads(load(self, self._components_helper_filepath))
        for component_name, values in components.items():
            component = self.cpp_info.components[component_name]
            component.set_property("cmake_target_name", f"absl::{values['cmake_target']}")
            component.set_property("pkg_config_name", component_name)
            component.includedirs = ["include"]
            component.libs = values.get("libs", [])
            component.defines = values.get("defines", [])
            component.system_libs = values.get("system_libs", [])
            component.frameworks = values.get("frameworks", [])
            component.requires = values.get("requires", [])

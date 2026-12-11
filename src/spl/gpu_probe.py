"""Isolated minimal Vulkan 1.0 enumeration. No vulkaninfo dependency or installs."""

import ctypes as C
import ctypes.util
import json
import struct


def probe():
    name = C.util.find_library("vulkan") or "libvulkan.so.1"
    try:
        lib = C.CDLL(name)
    except OSError:
        return {"loader": False, "devices": [], "reason": "Vulkan loader is not installed."}

    class InstanceInfo(C.Structure):
        _fields_ = [
            ("sType", C.c_uint32),
            ("pNext", C.c_void_p),
            ("flags", C.c_uint32),
            ("pApplicationInfo", C.c_void_p),
            ("enabledLayerCount", C.c_uint32),
            ("ppEnabledLayerNames", C.c_void_p),
            ("enabledExtensionCount", C.c_uint32),
            ("ppEnabledExtensionNames", C.c_void_p),
        ]

    lib.vkCreateInstance.argtypes = [C.POINTER(InstanceInfo), C.c_void_p, C.POINTER(C.c_void_p)]
    lib.vkEnumeratePhysicalDevices.argtypes = [C.c_void_p, C.POINTER(C.c_uint32), C.c_void_p]
    lib.vkGetPhysicalDeviceProperties.argtypes = [C.c_void_p, C.c_void_p]
    lib.vkGetPhysicalDeviceMemoryProperties.argtypes = [C.c_void_p, C.c_void_p]
    lib.vkDestroyInstance.argtypes = [C.c_void_p, C.c_void_p]

    class ApplicationInfo(C.Structure):
        _fields_ = [
            ("sType", C.c_uint32),
            ("pNext", C.c_void_p),
            ("pApplicationName", C.c_char_p),
            ("applicationVersion", C.c_uint32),
            ("pEngineName", C.c_char_p),
            ("engineVersion", C.c_uint32),
            ("apiVersion", C.c_uint32),
        ]

    application = ApplicationInfo(sType=0, apiVersion=(1 << 22) | (1 << 12))
    instance = C.c_void_p()
    info = InstanceInfo(sType=1, pApplicationInfo=C.addressof(application))
    code = lib.vkCreateInstance(C.byref(info), None, C.byref(instance))
    if code:
        return {
            "loader": True,
            "devices": [],
            "reason": f"Vulkan could not create an instance (code {code}); check the driver ICD.",
        }
    try:
        n = C.c_uint32()
        code = lib.vkEnumeratePhysicalDevices(instance, C.byref(n), None)
        if code or n.value > 64:
            return {"loader": True, "devices": [], "reason": "Vulkan device enumeration failed."}
        devices = (C.c_void_p * n.value)()
        code = lib.vkEnumeratePhysicalDevices(instance, C.byref(n), devices)
        if code:
            return {"loader": True, "devices": [], "reason": "Vulkan device enumeration failed."}
        result = []
        for i, device in enumerate(devices):
            properties = C.create_string_buffer(4096)
            memory = C.create_string_buffer(1024)
            lib.vkGetPhysicalDeviceProperties(device, properties)
            lib.vkGetPhysicalDeviceMemoryProperties(device, memory)
            api, driver, vendor, product, kind = struct.unpack_from("5I", properties.raw)
            if kind == 4:  # VK_PHYSICAL_DEVICE_TYPE_CPU (e.g. Mesa llvmpipe)
                continue
            # VkPhysicalDeviceMemoryProperties: 32 memory types then heaps.
            heaps = struct.unpack_from("I", memory.raw, 260)[0]
            total = 0
            if heaps > 16:
                raise ValueError("Invalid Vulkan memory heap count")
            for h in range(heaps):
                size, flags = struct.unpack_from("QI", memory.raw, 264 + h * 16)
                if flags & 1:
                    total += size
            pci_bus = None
            if hasattr(lib, "vkGetPhysicalDeviceProperties2"):

                class PciInfo(C.Structure):
                    _fields_ = [
                        ("sType", C.c_uint32),
                        ("pNext", C.c_void_p),
                        ("pciDomain", C.c_uint32),
                        ("pciBus", C.c_uint32),
                        ("pciDevice", C.c_uint32),
                        ("pciFunction", C.c_uint32),
                    ]

                class Properties2(C.Structure):
                    _fields_ = [("sType", C.c_uint32), ("pNext", C.c_void_p), ("data", C.c_ubyte * 4096)]

                pci = PciInfo(sType=1000212000)
                props2 = Properties2(sType=1000059001, pNext=C.addressof(pci))
                lib.vkGetPhysicalDeviceProperties2.argtypes = [C.c_void_p, C.c_void_p]
                lib.vkGetPhysicalDeviceProperties2(device, C.byref(props2))
                if any((pci.pciDomain, pci.pciBus, pci.pciDevice, pci.pciFunction)):
                    pci_bus = f"{pci.pciDomain:04x}:{pci.pciBus:02x}:{pci.pciDevice:02x}.{pci.pciFunction}"
            result.append(
                {
                    "index": i,
                    "pci_bus": pci_bus,
                    "name": properties.raw[20:276].split(b"\0")[0].decode(errors="replace"),
                    "vendor_id": vendor,
                    "device_id": product,
                    "device_type": kind,
                    "driver_version": driver,
                    "memory_bytes": total,
                    "api_version": api,
                }
            )
        return {"loader": True, "devices": result, "reason": None if result else "No device ICD is visible to Vulkan."}
    finally:
        lib.vkDestroyInstance(instance, None)


if __name__ == "__main__":
    print(json.dumps(probe()))

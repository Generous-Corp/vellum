"""Read bounded load commands from thin little-endian 64-bit Mach-O files."""
import struct


def load_commands(data: bytes) -> list[tuple[int, int, int]]:
    if len(data) < 32 or data[:4] != b"\xcf\xfa\xed\xfe":
        raise ValueError("not a thin little-endian Mach-O 64 file")
    count, size = struct.unpack_from("<II", data, 16)
    end, offset = 32 + size, 32
    if end > len(data):
        raise ValueError("truncated Mach-O load commands")
    result = []
    for _ in range(count):
        if offset + 8 > end:
            raise ValueError("truncated Mach-O command")
        command, length = struct.unpack_from("<II", data, offset)
        if length < 8 or length % 8 or offset + length > end:
            raise ValueError("invalid Mach-O command size")
        result.append((command, offset, length))
        offset += length
    if offset != end:
        raise ValueError("invalid Mach-O command count")
    return result

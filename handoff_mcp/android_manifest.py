"""Read Android binary XML using the AOSP ResourceTypes chunk layout."""

import struct
import xml.etree.ElementTree as ET


def _pool(chunk):
    _, header, size = struct.unpack_from("<HHI", chunk)
    count, _, flags, start, _ = struct.unpack_from("<IIIII", chunk, 8)
    if count > 1000000 or header + count * 4 > size or not header <= start <= size:
        raise ValueError("Manifest 字符串池越界")
    utf8 = bool(flags & 0x100)
    unit, mask, shift = (1, 0x80, 8) if utf8 else (2, 0x8000, 16)

    def length(position):
        value = int.from_bytes(chunk[position:position + unit], "little")
        position += unit
        if value & mask:
            value = ((value & (mask - 1)) << shift) | int.from_bytes(chunk[position:position + unit], "little")
            position += unit
        return value, position

    result = []
    for index in range(count):
        position = start + struct.unpack_from("<I", chunk, header + index * 4)[0]
        size, position = length(position)
        if utf8:
            size, position = length(position)
        end = position + size * unit
        if end + unit > len(chunk) or any(chunk[end:end + unit]):
            raise ValueError("Manifest 字符串数据越界")
        result.append(chunk[position:end].decode("utf-8" if utf8 else "utf-16le"))
    return result


def parse_manifest(data):
    if data.lstrip().startswith(b"<"):
        if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
            raise ValueError("Manifest 不支持 DTD 或实体定义")
        root = ET.fromstring(data)
    else:
        try:
            kind, position, size = struct.unpack_from("<HHI", data)
            if kind != 3 or size != len(data) or position < 8:
                raise ValueError("Manifest XML 头无效")
            strings, stack, root = [], [], None

            def text(index):
                return "" if index == 0xFFFFFFFF else strings[index]

            def name(namespace, index):
                uri = text(namespace)
                return "{" + uri + "}" + text(index) if uri else text(index)

            while position < size:
                chunk_type, header, chunk_size = struct.unpack_from("<HHI", data, position)
                if header < 8 or chunk_size < header or position + chunk_size > size:
                    raise ValueError("Manifest XML 块越界")
                chunk = data[position:position + chunk_size]
                if chunk_type == 1:
                    strings = _pool(chunk)
                elif chunk_type == 0x102:
                    namespace, tag, attribute_start, width, count = struct.unpack_from("<IIHHH", chunk, header)
                    if width < 20 or header + attribute_start + width * count > chunk_size:
                        raise ValueError("Manifest 属性列表越界")
                    attributes = {}
                    for index in range(count):
                        offset = header + attribute_start + width * index
                        ns, key, raw, _, _, value_type, value = struct.unpack_from("<IIIHBBI", chunk, offset)
                        if raw != 0xFFFFFFFF:
                            value = text(raw)
                        elif value_type == 3:
                            value = text(value)
                        elif value_type == 0x12:
                            value = "true" if value else "false"
                        elif value_type in (1, 2):
                            value = ("@" if value_type == 1 else "?") + f"0x{value:08x}"
                        elif value_type == 0x10:
                            value = str(struct.unpack("<i", struct.pack("<I", value))[0])
                        else:
                            value = f"0x{value:08x}"
                        attributes[name(ns, key)] = value
                    element = ET.Element(name(namespace, tag), attributes)
                    if stack:
                        stack[-1].append(element)
                    elif root is None:
                        root = element
                    else:
                        raise ValueError("Manifest 有多个根节点")
                    stack.append(element)
                elif chunk_type == 0x103:
                    namespace, tag = struct.unpack_from("<II", chunk, header)
                    if not stack or stack.pop().tag != name(namespace, tag):
                        raise ValueError("Manifest 结束标签不匹配")
                position += chunk_size
            if root is None or stack:
                raise ValueError("Manifest XML 不完整")
        except (struct.error, IndexError, UnicodeError) as exc:
            raise ValueError("Manifest 二进制结构无效") from exc
    android = "{http://schemas.android.com/apk/res/android}"
    components = []
    for element in root.iter():
        if element.tag in ("activity", "activity-alias", "service", "receiver", "provider"):
            components.append({"type": element.tag, "name": element.get(android + "name"),
                               "exported": element.get(android + "exported"),
                               "permission": element.get(android + "permission")})
    return {"xml": ET.tostring(root, encoding="unicode"), "package": root.get("package"),
            "version_code": root.get(android + "versionCode"), "version_name": root.get(android + "versionName"),
            "permissions": [item.get(android + "name") for item in root.findall("uses-permission")],
            "components": components}

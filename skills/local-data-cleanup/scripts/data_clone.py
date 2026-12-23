"""Read which files share blocks as APFS clones, without starting a command."""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import sys

ATTR_BIT_MAP_COUNT = 5
ATTR_CMN_RETURNED_ATTRS = 0x80000000
ATTR_CMNEXT_PRIVATESIZE = 0x00000008
ATTR_CMNEXT_CLONEID = 0x00000100
FSOPT_NOFOLLOW = 0x00000001
FSOPT_ATTR_CMN_EXTENDED = 0x00000020
MIN_CLONE_BYTES = 4096


class AttrList(ctypes.Structure):
    _fields_ = [
        ("bitmapcount", ctypes.c_ushort),
        ("reserved", ctypes.c_uint16),
        ("commonattr", ctypes.c_uint32),
        ("volattr", ctypes.c_uint32),
        ("dirattr", ctypes.c_uint32),
        ("fileattr", ctypes.c_uint32),
        ("forkattr", ctypes.c_uint32),
    ]


class CloneReply(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 4
    _fields_ = [
        ("length", ctypes.c_uint32),
        ("returned", ctypes.c_uint32 * 5),
        ("private", ctypes.c_int64),
        ("clone_id", ctypes.c_uint64),
    ]


def load_getattrlist() -> ctypes._CFuncPtr | None:
    if sys.platform != "darwin":
        return None
    library = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    function = library.getattrlist
    function.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong]
    function.restype = ctypes.c_int
    return function


GETATTRLIST = load_getattrlist()
REQUEST = AttrList(
    ATTR_BIT_MAP_COUNT, 0, ATTR_CMN_RETURNED_ATTRS, 0, 0, 0, ATTR_CMNEXT_PRIVATESIZE | ATTR_CMNEXT_CLONEID
)


def clone_of(path: str) -> tuple[int, int] | None:
    """Return the clone identifier and the bytes only this file uses, or None when the file system has neither."""
    if GETATTRLIST is None:
        return None
    reply = CloneReply()
    options = FSOPT_NOFOLLOW | FSOPT_ATTR_CMN_EXTENDED
    failed = GETATTRLIST(os.fsencode(path), ctypes.byref(REQUEST), ctypes.byref(reply), ctypes.sizeof(reply), options)
    if failed or reply.length < ctypes.sizeof(reply) or not reply.clone_id:
        return None
    return reply.clone_id, reply.private

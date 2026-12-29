#!/usr/bin/env python3
"""Receptor Wi-Fi do AirControl para Windows (Python 3 puro, sem dependências externas).

Uso:
    python aircontrol_pc.py
    python aircontrol_pc.py --port 5055 --name "Meu PC"
    python aircontrol_pc.py --dry-run
"""

from __future__ import annotations

import argparse
import ctypes
import socket
import sys
import threading
import time
from typing import Callable, Optional

DEFAULT_PORT = 5055
DISCOVER_MSG = "AIRCONTROL_DISCOVER"
DISCOVER_REPLY_PREFIX = "AIRCONTROL_PC|"

# USB HID Modifier bits -> Windows Virtual-Key codes (vk, extended)
MODIFIER_MAP = (
    (0x01, 0xA2, False),  # Left Ctrl
    (0x02, 0xA0, False),  # Left Shift
    (0x04, 0xA4, False),  # Left Alt
    (0x08, 0x5B, True),   # Left Win
    (0x10, 0xA3, True),   # Right Ctrl
    (0x20, 0xA1, False),  # Right Shift
    (0x40, 0xA5, True),   # Right Alt
    (0x80, 0x5C, True),   # Right Win
)

# USB HID Keyboard usage codes -> Windows Virtual-Key codes
HID_KEY_MAP = {
    0x28: 0x0D,  # Enter
    0x29: 0x1B,  # Escape
    0x2A: 0x08,  # Backspace
    0x2B: 0x09,  # Tab
    0x2C: 0x20,  # Space
    0x49: 0x2D,  # Insert
    0x4A: 0x24,  # Home
    0x4B: 0x21,  # Page Up
    0x4C: 0x2E,  # Delete
    0x4D: 0x23,  # End
    0x4E: 0x22,  # Page Down
    0x4F: 0x27,  # Right Arrow
    0x50: 0x25,  # Left Arrow
    0x51: 0x28,  # Down Arrow
    0x52: 0x26,  # Up Arrow
}
# Letters A-Z (0x04..0x1D -> 0x41..0x5A)
for _i in range(26):
    HID_KEY_MAP[0x04 + _i] = 0x41 + _i
# Digits 1-9 (0x1E..0x26 -> 0x31..0x39) and 0 (0x27 -> 0x30)
for _i in range(9):
    HID_KEY_MAP[0x1E + _i] = 0x31 + _i
HID_KEY_MAP[0x27] = 0x30
# Function keys F1-F12 (0x3A..0x45 -> 0x70..0x7B)
for _i in range(12):
    HID_KEY_MAP[0x3A + _i] = 0x70 + _i

EXTENDED_HID_KEYS = set(range(0x49, 0x53))

# USB HID Consumer Page media usages -> Windows Virtual-Key codes
HID_MEDIA_MAP = {
    0xB5: 0xB0,  # Next Track
    0xB6: 0xB1,  # Previous Track
    0xB7: 0xB2,  # Stop
    0xCD: 0xB3,  # Play / Pause
    0xE2: 0xAD,  # Mute
    0xE9: 0xAF,  # Volume Up
    0xEA: 0xAE,  # Volume Down
}


class WinInput:
    """Envia mouse, teclado e mídia via Win32 SendInput (sem pacotes externos)."""

    INPUT_MOUSE = 0
    INPUT_KEYBOARD = 1
    MOUSEEVENTF_MOVE = 0x0001
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    MOUSEEVENTF_RIGHTDOWN = 0x0008
    MOUSEEVENTF_RIGHTUP = 0x0010
    MOUSEEVENTF_MIDDLEDOWN = 0x0020
    MOUSEEVENTF_MIDDLEUP = 0x0040
    MOUSEEVENTF_WHEEL = 0x0800
    KEYEVENTF_EXTENDEDKEY = 0x0001
    KEYEVENTF_KEYUP = 0x0002
    WHEEL_DELTA = 120

    def __init__(self) -> None:
        from ctypes import wintypes

        ulong_ptr = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ulong_ptr),
            ]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ulong_ptr),
            ]

        class HARDWAREINPUT(ctypes.Structure):
            _fields_ = [
                ("uMsg", wintypes.DWORD),
                ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD),
            ]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [
                ("mi", MOUSEINPUT),
                ("ki", KEYBDINPUT),
                ("hi", HARDWAREINPUT),
            ]

        class INPUT(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [
                ("type", wintypes.DWORD),
                ("u", _INPUT_UNION),
            ]

        self._MOUSEINPUT = MOUSEINPUT
        self._KEYBDINPUT = KEYBDINPUT
        self._INPUT = INPUT
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        self._user32.SendInput.restype = wintypes.UINT
        try:
            self._user32.SetProcessDPIAware()
        except Exception:
            pass

    def _send(self, *inputs) -> None:
        arr = (self._INPUT * len(inputs))(*inputs)
        self._user32.SendInput(len(inputs), arr, ctypes.sizeof(self._INPUT))

    def _mouse(self, flags: int, dx: int = 0, dy: int = 0, data: int = 0):
        inp = self._INPUT()
        inp.type = self.INPUT_MOUSE
        inp.mi = self._MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
        return inp

    def _key_event(self, vk: int, up: bool = False, extended: bool = False):
        flags = 0
        if extended:
            flags |= self.KEYEVENTF_EXTENDEDKEY
        if up:
            flags |= self.KEYEVENTF_KEYUP
        inp = self._INPUT()
        inp.type = self.INPUT_KEYBOARD
        inp.ki = self._KEYBDINPUT(vk, 0, flags, 0, 0)
        return inp

    def move(self, dx: int, dy: int, wheel: int = 0) -> None:
        events = []
        if dx or dy:
            events.append(self._mouse(self.MOUSEEVENTF_MOVE, dx, dy))
        if wheel:
            events.append(self._mouse(self.MOUSEEVENTF_WHEEL, data=wheel * self.WHEEL_DELTA))
        if events:
            self._send(*events)

    def click(self, button: int) -> None:
        if button == 2:
            down, up = self.MOUSEEVENTF_RIGHTDOWN, self.MOUSEEVENTF_RIGHTUP
        elif button == 4:
            down, up = self.MOUSEEVENTF_MIDDLEDOWN, self.MOUSEEVENTF_MIDDLEUP
        else:
            down, up = self.MOUSEEVENTF_LEFTDOWN, self.MOUSEEVENTF_LEFTUP
        self._send(self._mouse(down), self._mouse(up))

    def key(self, code: int, modifier: int = 0) -> None:
        vk = HID_KEY_MAP.get(code)
        if vk is None:
            print(f"[aviso] tecla HID não mapeada: 0x{code:02X}")
            return
        ext = code in EXTENDED_HID_KEYS
        mods = [(m_vk, m_ext) for bit, m_vk, m_ext in MODIFIER_MAP if modifier & bit]
        if mods:
            self._send(*(self._key_event(m_vk, False, m_ext) for m_vk, m_ext in mods))
        self._send(self._key_event(vk, False, ext))
        time.sleep(0.01)
        self._send(self._key_event(vk, True, ext))
        if mods:
            self._send(*(self._key_event(m_vk, True, m_ext) for m_vk, m_ext in reversed(mods)))

    def media(self, usage: int) -> None:
        vk = HID_MEDIA_MAP.get(usage)
        if vk is None:
            print(f"[aviso] mídia HID não mapeada: 0x{usage:02X}")
            return
        self._send(self._key_event(vk, False, True), self._key_event(vk, True, True))


class DryRunInput:
    """Backend de simulação para testes ou sistemas sem Win32."""

    def __init__(self, log: Callable[[str], None] = print) -> None:
        self._log = log

    def move(self, dx: int, dy: int, wheel: int = 0) -> None:
        self._log(f"[dry-run] move dx={dx} dy={dy} wheel={wheel}")

    def click(self, button: int) -> None:
        self._log(f"[dry-run] click button={button}")

    def key(self, code: int, modifier: int = 0) -> None:
        self._log(f"[dry-run] key code=0x{code:02X} modifier=0x{modifier:02X} vk={HID_KEY_MAP.get(code)}")

    def media(self, usage: int) -> None:
        self._log(f"[dry-run] media usage=0x{usage:02X} vk={HID_MEDIA_MAP.get(usage)}")


def dispatch_command(line: str, backend) -> Optional[str]:
    """Processa uma linha de comando do protocolo AirControl."""
    parts = line.strip().split()
    if not parts:
        return None
    cmd = parts[0]
    try:
        if cmd == "M" and len(parts) == 4:
            backend.move(int(parts[1]), int(parts[2]), int(parts[3]))
        elif cmd == "C" and len(parts) == 2:
            backend.click(int(parts[1]))
        elif cmd == "K" and len(parts) == 3:
            backend.key(int(parts[1]), int(parts[2]))
        elif cmd == "D" and len(parts) == 2:
            backend.media(int(parts[1]))
        elif cmd == "PING":
            return "PONG"
        else:
            return f"ERR desconhecido: {cmd}"
    except ValueError:
        return f"ERR parametros invalidos: {line}"
    return None


def local_ips() -> list[str]:
    ips: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            primary = s.getsockname()[0]
            if primary and not primary.startswith("127."):
                ips.append(primary)
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


def run_discovery(port: int, name: str, stop_event: threading.Event) -> None:
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    udp.bind(("0.0.0.0", port))
    udp.settimeout(0.5)
    reply = f"{DISCOVER_REPLY_PREFIX}{name}|{port}\n".encode("utf-8")
    try:
        while not stop_event.is_set():
            try:
                data, addr = udp.recvfrom(512)
            except socket.timeout:
                continue
            except OSError:
                break
            if data.decode("utf-8", errors="ignore").strip() == DISCOVER_MSG:
                try:
                    udp.sendto(reply, addr)
                except OSError:
                    pass
    finally:
        udp.close()


def handle_client(conn: socket.socket, addr, name: str, backend) -> None:
    print(f"[+] Celular conectado: {addr[0]}:{addr[1]}")
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    try:
        with conn, conn.makefile("r", encoding="utf-8", errors="ignore", newline="\n") as reader:
            first = reader.readline()
            if not first:
                return
            if first.strip().startswith("HELLO"):
                conn.sendall(f"OK {name}\n".encode("utf-8"))
            else:
                # Se não houver handshake, ainda ignora com segurança e fecha.
                conn.sendall(b"ERR HELLO esperado\n")
                return
            for line in reader:
                reply = dispatch_command(line, backend)
                if reply:
                    conn.sendall((reply + "\n").encode("utf-8"))
    except OSError as exc:
        print(f"[!] Conexão encerrada ({addr[0]}): {exc}")
    finally:
        print(f"[-] Celular desconectado: {addr[0]}:{addr[1]}")


def serve(port: int, name: str, backend) -> None:
    stop_event = threading.Event()
    disc = threading.Thread(target=run_discovery, args=(port, name, stop_event), daemon=True)
    disc.start()

    tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    tcp.bind(("0.0.0.0", port))
    tcp.listen(4)
    tcp.settimeout(0.5)

    ips = local_ips()
    print("=== AirControl Wi-Fi Receptor ===")
    print(f"Computador: {name}")
    print(f"Porta TCP/UDP: {port}")
    if ips:
        print("IP(s) na rede local:")
        for ip in ips:
            print(f"  - {ip}")
    else:
        print("IP local não detectado automaticamente (use 'ipconfig').")
    print("Se o celular não encontrar, libere o Python no Firewall do Windows (rede privada).")
    print("Pressione Ctrl+C para encerrar.\n")

    current_conn: Optional[socket.socket] = None
    conn_lock = threading.Lock()

    def client_runner(c: socket.socket, addr) -> None:
        try:
            handle_client(c, addr, name, backend)
        finally:
            with conn_lock:
                nonlocal current_conn
                if current_conn is c:
                    current_conn = None

    try:
        while True:
            try:
                conn, addr = tcp.accept()
            except socket.timeout:
                continue
            with conn_lock:
                if current_conn is not None:
                    try:
                        current_conn.close()
                    except OSError:
                        pass
                current_conn = conn
            threading.Thread(target=client_runner, args=(conn, addr), daemon=True).start()
    except KeyboardInterrupt:
        print("\nEncerrando receptor...")
    finally:
        stop_event.set()
        with conn_lock:
            if current_conn is not None:
                try:
                    current_conn.close()
                except OSError:
                    pass
        tcp.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Receptor Wi-Fi do AirControl para Windows.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Porta TCP/UDP (padrão: 5055)")
    parser.add_argument("--name", default=socket.gethostname(), help="Nome exibido no celular")
    parser.add_argument("--dry-run", action="store_true", help="Apenas exibe os comandos recebidos")
    args = parser.parse_args()

    if args.dry_run:
        backend = DryRunInput()
    elif sys.platform == "win32":
        backend = WinInput()
    else:
        print("[aviso] Sistema não-Windows detectado; usando modo --dry-run.")
        backend = DryRunInput()

    serve(args.port, args.name, backend)


if __name__ == "__main__":
    main()

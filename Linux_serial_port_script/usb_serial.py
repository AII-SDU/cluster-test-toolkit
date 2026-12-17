#!/usr/bin/env python3
"""List USB serial adapters and receive or exchange serial data using pyserial."""

import argparse
import base64
import codecs
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import select
import sys
import termios
import time
import tty

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    sys.exit("缺少 pyserial，请先安装 python3-serial 或 pyserial。")


def list_usb_ports(as_json):
    aliases = sorted(Path("/dev/serial/by-path").glob("*"))
    ports = []
    for port in sorted(list_ports.comports()):
        if port.vid is None and not port.device.startswith(("/dev/ttyUSB", "/dev/ttyACM")):
            continue
        device = Path(port.device).resolve()
        stable_path = next((str(path) for path in aliases if path.resolve() == device), None)
        ports.append({
            "device": port.device,
            "description": port.description,
            "vid": f"{port.vid:04x}" if port.vid is not None else None,
            "pid": f"{port.pid:04x}" if port.pid is not None else None,
            "serial_number": port.serial_number,
            "location": port.location,
            "by_path": stable_path,
        })

    if as_json:
        print(json.dumps(ports, ensure_ascii=False, indent=2))
        return
    if not ports:
        print("未发现 USB 串口。")
        return
    for port in ports:
        print(f"{port['device']}  {port['description']}")
        print(f"  USB {port['vid']}:{port['pid']}，位置 {port['location']}")
        if port["by_path"]:
            print(f"  固定 USB 插口路径 {port['by_path']}")


def record_serial_event(stream, event, **fields):
    if stream is None:
        return
    record = {
        "event": event,
        "monotonic_ns": time.monotonic_ns(),
        "time": datetime.now(timezone.utc).isoformat(),
        **fields,
    }
    stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    stream.flush()


class TimestampedWriter:
    def __init__(self, stream):
        self.stream = stream
        self.at_line_start = True
        self.previous_was_cr = False

    def write(self, text, received_at):
        if not text:
            return
        prefix = f"[{received_at.astimezone().isoformat(sep=' ', timespec='microseconds')}] "
        output = []
        for character in text:
            if self.at_line_start and not (self.previous_was_cr and character == "\n"):
                output.append(prefix)
            output.append(character)
            self.at_line_start = character in "\r\n"
            self.previous_was_cr = character == "\r"
        self.stream.write("".join(output))
        self.stream.flush()


def read_serial(args):
    decoder = None
    if args.interactive or not args.hex:
        # bytes.decode rejects binary codecs such as hex before streaming starts.
        b"".decode(args.encoding)
    if not args.hex:
        decoder = codecs.getincrementaldecoder(args.encoding)(errors="replace")
    timestamped_output = TimestampedWriter(sys.stdout) if args.timestamp else None

    keyboard_fd = None
    if args.interactive:
        if not sys.stdin.isatty():
            raise ValueError("交互模式需要终端，请登录主机后运行，或使用 ssh -t")
        keyboard_fd = sys.stdin.fileno()
        keyboard_decoder = codecs.getincrementaldecoder(sys.stdin.encoding or "utf-8")(errors="replace")
        keyboard_encoder = codecs.getincrementalencoder(args.encoding)(errors="replace")
        line_ending = {"CR": "\r", "LF": "\n", "CRLF": "\r\n"}[args.eol]

    with ExitStack() as resources:
        log_file = None
        if args.output:
            log_file = resources.enter_context(Path(args.output).expanduser().open("ab"))

        connection = serial.Serial(
            port=None,
            baudrate=args.baud,
            bytesize=args.data_bits,
            parity=args.parity,
            stopbits=args.stop_bits,
            timeout=0.2,
            write_timeout=2 if args.interactive else None,
            exclusive=True,
        )
        connection.dtr = False
        connection.rts = False
        connection.port = args.port
        resources.enter_context(connection)

        events_file = None
        if args.events:
            events_file = resources.enter_context(
                Path(args.events).expanduser().open("x", encoding="utf-8")
            )
            record_serial_event(
                events_file, "capture_started", port=args.port, baud=args.baud,
                data_bits=args.data_bits, parity=args.parity, stop_bits=args.stop_bits,
            )

        serial_fd = connection.fileno()
        inputs = [serial_fd]
        if keyboard_fd is not None:
            saved_settings = termios.tcgetattr(keyboard_fd)
            resources.callback(termios.tcsetattr, keyboard_fd, termios.TCSANOW, saved_settings)
            tty.setcbreak(keyboard_fd, termios.TCSANOW)
            inputs.append(keyboard_fd)

        print(
            f"正在读取 {args.port}，{args.baud} 波特，"
            f"{args.data_bits}{args.parity}{args.stop_bits:g}。按 Ctrl+C 结束。",
            file=sys.stderr,
        )
        if args.interactive:
            print(f"交互模式已启用，键盘输入发送到串口，回车发送 {args.eol}。", file=sys.stderr)
        received = 0
        sent = 0
        received_at = None
        try:
            deadline = None if args.duration is None else time.monotonic() + args.duration
            while deadline is None or time.monotonic() < deadline:
                wait = 0.2
                if deadline is not None:
                    wait = min(wait, max(0, deadline - time.monotonic()))
                ready, _, _ = select.select(inputs, [], [], wait)
                if keyboard_fd in ready:
                    keys = os.read(keyboard_fd, 4096)
                    if not keys:
                        break
                    text = keyboard_decoder.decode(keys).replace("\r", "\n")
                    outgoing = keyboard_encoder.encode(text.replace("\n", line_ending))
                    if outgoing:
                        sent += connection.write(outgoing)
                if serial_fd not in ready:
                    continue
                data = connection.read(min(connection.in_waiting or 1, 65536))
                if not data:
                    continue
                received_ns = time.monotonic_ns()
                received_at = datetime.now(timezone.utc)
                if events_file is not None:
                    record_serial_event(
                        events_file, "receive", monotonic_ns=received_ns,
                        time=received_at.isoformat(), data_b64=base64.b64encode(data).decode("ascii"),
                    )
                received += len(data)
                if log_file is not None:
                    log_file.write(data)
                    log_file.flush()
                text = data.hex(" ") + "\n" if args.hex else decoder.decode(data)
                if timestamped_output is not None:
                    timestamped_output.write(text, received_at)
                else:
                    sys.stdout.write(text)
                    sys.stdout.flush()
        except KeyboardInterrupt:
            pass
        finally:
            record_serial_event(events_file, "capture_finished", received=received, sent=sent)
            if decoder is not None:
                text = decoder.decode(b"", final=True)
                if timestamped_output is not None:
                    timestamped_output.write(text, received_at)
                else:
                    sys.stdout.write(text)
                    sys.stdout.flush()
            if args.interactive:
                print(f"\n交互结束，共接收 {received} 字节，发送 {sent} 字节。", file=sys.stderr)
            else:
                print(f"\n接收结束，共 {received} 字节。", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description="USB 串口设备识别、信息读取与交互")
    commands = parser.add_subparsers(dest="command", required=True)

    listing = commands.add_parser("list", help="列出 USB 串口及固定 USB 插口路径")
    listing.add_argument("--json", action="store_true", help="以 JSON 输出设备信息")

    reading = commands.add_parser("read", help="读取串口，按 Ctrl+C 结束")
    reading.add_argument("--port", required=True, help="串口设备或 /dev/serial/by-path 下的路径")
    reading.add_argument("--baud", type=int, default=115200, help="波特率，默认 115200")
    reading.add_argument("--data-bits", type=int, choices=(5, 6, 7, 8), default=8, help="数据位，默认 8")
    reading.add_argument("--parity", choices=("N", "E", "O", "M", "S"), default="N", help="校验位，默认 N")
    reading.add_argument("--stop-bits", type=float, choices=(1, 1.5, 2), default=1, help="停止位，默认 1")
    reading.add_argument("--encoding", default="utf-8", help="显示文本时的编码，默认 utf-8")
    reading.add_argument("--hex", action="store_true", help="以十六进制显示接收的数据")
    reading.add_argument("--timestamp", action="store_true", help="在显示的每行前添加本地接收时间，含微秒和时区")
    reading.add_argument("--duration", type=float, help="读取时长，单位秒，默认持续读取")
    reading.add_argument("--output", help="追加保存接收的原始字节到文件")
    reading.add_argument("--events", help="新建带单调时钟和 UTC 时间戳的接收事件 JSONL")
    reading.add_argument("--interactive", action="store_true", help="启用键盘输入转发，按 Ctrl+C 结束")
    reading.add_argument("--eol", choices=("CR", "LF", "CRLF"), default="CR", help="交互模式的回车格式，默认 CR")

    args = parser.parse_args()
    if args.command == "read":
        if args.baud <= 0:
            parser.error("波特率必须大于 0")
        if args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
            parser.error("读取时长必须是大于 0 的有限数值")
    try:
        if args.command == "list":
            list_usb_ports(args.json)
        else:
            read_serial(args)
    except KeyboardInterrupt:
        return 0
    except BrokenPipeError:
        return 0
    except (OSError, ValueError, LookupError) as error:
        print(f"读取失败，{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

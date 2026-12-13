#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dayu-research-site 静态服务：在 http.server 基础上补 HTTP Range 支持。

背景：CPython SimpleHTTPRequestHandler 不支持 Range 请求（一律 200 全量），
音频元素无法定位，点击时间戳跳转会从头重播。本脚本仅覆盖 send_head 的
Range 语义（单区间，206/416）与对应长度的拷贝，其余行为与 http.server 一致。
启动：python3 serve.py（监听 0.0.0.0:$PORT，PORT 缺省 8000）。
"""
import os
import re
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)$")


class RangeHandler(SimpleHTTPRequestHandler):
    def send_head(self):
        self._copy_len = None
        path = self.translate_path(self.path)
        if os.path.isdir(path):
            return super().send_head()
        try:
            f = open(path, "rb")
        except OSError:
            self.send_error(404, "File not found")
            return None
        try:
            fs = os.fstat(f.fileno())
            size = fs.st_size
            rng = self.headers.get("Range")
            m = RANGE_RE.match(rng.strip()) if rng else None
            if not m:
                self.send_response(200)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(size))
                ctype = self.guess_type(path)
                if ctype:
                    self.send_header("Content-Type", ctype)
                self.send_header("Last-Modified", self.date_time_string(fs.st_mtime))
                self.end_headers()
                self._copy_len = size
                return f
            start_s, end_s = m.group(1), m.group(2)
            if start_s == "" and end_s == "":
                self.send_error(400, "Invalid Range")
                f.close()
                return None
            if start_s == "":  # 后缀区间：最后 N 字节
                start = max(0, size - int(end_s))
                end = size - 1
            else:
                start = int(start_s)
                end = int(end_s) if end_s else size - 1
            if start >= size or start > end:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.end_headers()
                f.close()
                return None
            end = min(end, size - 1)
            f.seek(start)
            self.send_response(206)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.send_header("Content-Length", str(end - start + 1))
            ctype = self.guess_type(path)
            if ctype:
                self.send_header("Content-Type", ctype)
            self.send_header("Last-Modified", self.date_time_string(fs.st_mtime))
            self.end_headers()
            self._copy_len = end - start + 1
            return f
        except Exception:
            f.close()
            raise

    def copyfile(self, source, outputfile):
        # 严格按响应 Content-Length 拷贝，Range 响应不得越界写入
        remaining = self._copy_len
        if remaining is None:
            super().copyfile(source, outputfile)
            return
        try:
            while remaining > 0:
                buf = source.read(min(65536, remaining))
                if not buf:
                    break
                outputfile.write(buf)
                remaining -= len(buf)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, fmt, *args):
        pass  # 静默访问日志


def main():
    port = int(os.environ.get("PORT", "8000"))
    handler = partial(RangeHandler, directory=os.path.dirname(os.path.abspath(__file__)))
    ThreadingHTTPServer(("0.0.0.0", port), handler).serve_forever()


if __name__ == "__main__":
    main()

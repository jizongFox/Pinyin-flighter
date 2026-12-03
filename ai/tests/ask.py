"""Health check: send one known request to the aipinyin socket and print the reply.

usage: ask.py <socket>    (prints "1 0" when the model ranks 动量 above 栋梁 after 量化交易)
"""

import socket
import sys

s = socket.socket(socket.AF_UNIX)
s.settimeout(5)
s.connect(sys.argv[1])
s.sendall("AIP1\t我在研究量化交易的\t0\t栋梁\t1\t动量\n".encode())
print(s.makefile(encoding="utf-8").readline().strip())

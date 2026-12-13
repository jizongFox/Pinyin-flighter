"""End-to-end browser dialogue capture, local scoring, and Rime menu test."""

import os
from pathlib import Path
import subprocess

from test_server import AI


def main():
    evaluation = Path(os.environ.get('AIPINYIN_EVAL_DIR', AI / 'eval'))
    subprocess.run(['/usr/bin/python3', '-B', evaluation / 'dialogue_probe.py', '--browser',
                    '--rime', evaluation], env=dict(os.environ, HF_HUB_OFFLINE='1'), check=True, timeout=120)


if __name__ == '__main__':
    main()

"""Ponto de entrada dos executáveis empacotados com PyInstaller.

Mantido separado de ``audio_network_stream.cli`` porque o PyInstaller gera o
executável a partir de um script; toda a lógica continua no pacote.
"""

from __future__ import annotations

import sys

from audio_network_stream.cli import main

if __name__ == "__main__":
    sys.exit(main())

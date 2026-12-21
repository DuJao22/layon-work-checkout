#!/usr/bin/env python3
"""Gera o par de chaves VAPID do Web Push do Layon Work.

Uso:  python3 tools/gerar_vapid.py
Cole os três valores no Render (Environment) — nunca no código, no
repositório ou no chat. A chave privada é segredo: quem tem ela pode
enviar notificação fingindo ser o Layon Work.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "app"))
from layonwork.push import gerar_par_vapid  # noqa: E402

if __name__ == "__main__":
    publica, privada = gerar_par_vapid()
    print("Cole no Render (Environment do serviço layon-work):\n")
    print(f"VAPID_PUBLIC_KEY={publica}")
    print(f"VAPID_PRIVATE_KEY={privada}")
    print("VAPID_SUBJECT=mailto:seu-email@exemplo.com")
    print("\nTroque o e-mail pelo seu e guarde a chave privada só no Render.")

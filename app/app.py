#!/usr/bin/env python3
"""Ponto de entrada do Layon Work.

Local:  python3 app.py            (http://localhost:8000, SQLite local)
Render: PORT e as variáveis ADMIN_USUARIO, ADMIN_SENHA, TURSO_URL,
        TURSO_TOKEN vêm do ambiente — nunca do código.
"""
import sys

from layonwork.db import DBError
from layonwork.web import servir

if __name__ == "__main__":
    try:
        servir()
    except DBError as e:
        # Mensagem já é genérica (nunca contém URL/token/senha). Sem
        # traceback: log de deploy não pode vazar segredo.
        print(f"Layon Work não subiu: {e}", file=sys.stderr, flush=True)
        sys.exit(1)

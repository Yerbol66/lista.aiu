"""Общая настройка тестов: всегда временная папка данных — рабочая база не затрагивается."""
import os
import tempfile

os.environ["LISTA_DATA_DIR"] = tempfile.mkdtemp(prefix="lista-test-")

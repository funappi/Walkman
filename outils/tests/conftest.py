import importlib.machinery
import importlib.util
import os
import sys

import pytest

OUTILS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, OUTILS)  # pour « import serveur »


@pytest.fixture(scope="session")
def moteur():
    """Le vrai module telechargeur.pyw (son extension .pyw demande un loader explicite)."""
    loader = importlib.machinery.SourceFileLoader(
        "telechargeur", os.path.join(OUTILS, "telechargeur.pyw"))
    spec = importlib.util.spec_from_loader("telechargeur", loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules["telechargeur"] = module
    loader.exec_module(module)
    return module

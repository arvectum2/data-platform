"""Offline sidecar wiring checks; no socket or model initialization."""
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

PATH = Path(__file__).resolve().parents[1] / "scripts/reranker_server.py"
SPEC = importlib.util.spec_from_file_location("reranker_server_fixture", PATH)
server = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(server)


@pytest.mark.parametrize("options, expected", [({}, False), ({"local_files_only": True}, True)])
def test_loader_preserves_model_identity_and_warmups(monkeypatch, options, expected):
    model = Mock()
    model.predict.side_effect = lambda pairs: [float(i + 1) for i in range(len(pairs))]
    factory = Mock(return_value=model)
    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(CrossEncoder=factory))
    runtime = server.CrossEncoderRuntime("model-id", max_pairs=20, max_pair_chars=12000, **options)
    factory.assert_called_once_with("model-id", local_files_only=expected)
    assert runtime.model_name == "model-id"
    assert model.predict.call_count == 3
    assert all(len(call.args[0]) == 3 for call in model.predict.call_args_list)
    assert runtime.score_pairs((("query", "passage"),)) == (1.0,)


@pytest.mark.parametrize("flag, expected", [([], False), (["--local-files-only"], True)])
def test_cli_wires_option_without_opening_a_socket(monkeypatch, flag, expected):
    runtime = Mock()
    listener = Mock()
    monkeypatch.setattr(server, "CrossEncoderRuntime", runtime)
    monkeypatch.setattr(server, "ThreadingHTTPServer", listener)
    monkeypatch.setattr(sys, "argv", ["reranker", "--model", "model-id", *flag])
    assert server.main() == 0
    runtime.assert_called_once_with("model-id", max_pairs=20, max_pair_chars=12000,
                                    local_files_only=expected)
    assert listener.call_args.args[0] == ("127.0.0.1", 8091)
    listener.return_value.serve_forever.assert_called_once_with()


def test_local_cache_failure_prevents_listener(monkeypatch):
    factory = Mock(side_effect=OSError("synthetic missing cached model"))
    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(CrossEncoder=factory))
    listener = Mock()
    monkeypatch.setattr(server, "ThreadingHTTPServer", listener)
    monkeypatch.setattr(sys, "argv", ["reranker", "--model", "model-id", "--local-files-only"])
    with pytest.raises(OSError, match="missing cached model"):
        server.main()
    factory.assert_called_once_with("model-id", local_files_only=True)
    listener.assert_not_called()

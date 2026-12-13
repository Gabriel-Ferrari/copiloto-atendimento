"""A fila de modelos e os embeddings montados com os padrões do config.py, sem chamar a API de nenhum."""

from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

from langchain_aws import BedrockEmbeddings, ChatBedrockConverse
from langchain_google_genai import ChatGoogleGenerativeAI, GoogleGenerativeAIEmbeddings

from copiloto.config import Configuracoes
from copiloto.dependencias import criar_embeddings, criar_modelos


def test_fila_com_o_gemini_de_primeira_reserva(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "falsa")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-2")
    principal, reserva, *_ = criar_modelos(Configuracoes(_env_file=None))
    assert isinstance(principal, ChatBedrockConverse)
    # o Bedrock bloqueado derruba todos os de lá: a primeira reserva é de outro provedor, e passa a vez na hora
    assert isinstance(reserva, ChatGoogleGenerativeAI) and reserva.max_retries == 1


def test_embeddings_do_provedor_do_modelo(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "falsa")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-2")
    gemini = criar_embeddings(Configuracoes(_env_file=None))
    assert isinstance(gemini, GoogleGenerativeAIEmbeddings) and gemini.output_dimensionality == 768
    titan = Configuracoes(_env_file=None, modelo_embeddings="amazon.titan-embed-text-v2:0", dimensoes_embeddings=1024)
    assert isinstance(criar_embeddings(titan), BedrockEmbeddings)


def test_embeddings_do_gemini_tentam_de_novo_num_erro_passageiro(monkeypatch):
    respostas = [(500, b'{"error": {"code": 500}}'), (200, b'{"embeddings": [{"values": [0.5, 1.0]}]}')]

    class Instavel(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            codigo, corpo = respostas.pop(0)
            self.send_response(codigo)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", 0), Instavel) as servidor:
        Thread(target=servidor.serve_forever, daemon=True).start()
        monkeypatch.setenv("GOOGLE_API_KEY", "falsa")
        monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", f"http://127.0.0.1:{servidor.server_port}")
        assert criar_embeddings(Configuracoes(_env_file=None)).embed_query("pix") == [0.5, 1.0]
        servidor.shutdown()
    assert not respostas

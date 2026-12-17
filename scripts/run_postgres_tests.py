"""Developer-only: provision a disposable loopback Postgres/pgvector with pgserver binaries."""
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from cryptography.fernet import Fernet
import pgserver


def main():
    binaries=Path(pgserver.__file__).parent/"pginstall"/"bin"
    with tempfile.TemporaryDirectory(prefix="tokenai-pg-") as temp:
        data=Path(temp)/"data"
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1",0))
            port=reserve.getsockname()[1]
        subprocess.run([str(binaries/"initdb"),"-D",str(data),"-U","postgres","-A","trust","--no-locale","-E","UTF8"],
                       stdout=subprocess.DEVNULL,check=True)
        args=[str(binaries/"postgres"),"-D",str(data),"-h","127.0.0.1","-p",str(port),"-c","unix_socket_directories="]
        with open(Path(temp)/"postgres.log","w+") as output:
            server=subprocess.Popen(args,stdout=output,stderr=output)
            try:
                for _ in range(60):
                    if server.poll() is not None:break
                    try:
                        with socket.create_connection(("127.0.0.1",port),.1):pass
                        break
                    except OSError:time.sleep(.1)
                else:raise RuntimeError("Local Postgres did not start")
                if server.poll() is not None:
                    output.seek(0)
                    raise RuntimeError(output.read())
                emp={**os.environ,"DATABASE_URL":f"postgresql+asyncpg://postgres@127.0.0.1:{port}/postgres",
                     "KEYRING":Fernet.generate_key().decode(),"ADMIN_IDS":"[999]","EMBEDDING_MODEL":"",
                     "TOKENAI_INTEGRATION":"1"}
                subprocess.run([sys.executable,"-m","alembic","upgrade","head"],env=emp,check=True)
                subprocess.run([sys.executable,"-m","pytest","-q"],env=emp,check=True)
                subprocess.run([sys.executable,"-m","alembic","downgrade","base"],env=emp,check=True)
                subprocess.run([sys.executable,"-m","alembic","upgrade","head"],env=emp,check=True)
            finally:
                if server.poll() is None:server.terminate()
                try:server.wait(10)
                except subprocess.TimeoutExpired:server.kill();server.wait()


if __name__=="__main__":main()

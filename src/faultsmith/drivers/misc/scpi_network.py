import socket


class SCPINetworkDevice:
    def __init__(self, address=None, port=5025):
        if not isinstance(address, str) and (address is not None):
            raise ValueError(f"Invalid address: `{address}`")
        if not isinstance(port, int):
            raise ValueError(f"Port `{port}` has to be of type int")
        if (port <= 0) or (port > 65535):
            raise ValueError(f"Port `{port}` is out of range 1-65535")

        self._address = address
        self._port = port
        self._socket = None

    def connect(self, address=None, port=None):
        if self._socket is None:
            if address is not None:
                if not isinstance(address, str):
                    raise ValueError(f"Invalid address: `{address}`")
                self._address = address
            if port is not None:
                if not isinstance(port, int):
                    raise ValueError(f"Port `{port}` has to be of type int")
                if (port <= 0) or (port > 65535):
                    raise ValueError(f"Port `{port}` number is out of range 1-65535")
                self._port = port

            self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._socket.connect((self._address, self._port))

    def disconnect(self):
        if self._socket is not None:
            self._socket.shutdown(socket.SHUT_RDWR)
            self._socket.close()
            self._socket = None

    def is_connected(self):
        if self._socket is not None:
            return True
        else:
            return False

    def scpi_query(self, query):
        if not self.is_connected():
            raise RuntimeError("Device not connected")
        self._socket.sendall((query + "\n").encode())
        readData = ""

        while True:
            dataBlock = self._socket.recv(4096 * 10)
            dataBlockStr = dataBlock.decode("utf-8")
            readData = readData + dataBlockStr
            if dataBlockStr[-1] == "\n":
                break

        return readData.strip()

    def scpi_command(self, command):
        if not self.is_connected():
            raise RuntimeError("Device not connected")
        self._socket.sendall((command + "\n").encode())
        return

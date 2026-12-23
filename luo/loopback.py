"""The standard server, without its reverse DNS lookup.

HTTPServer asks for the host name of its own address before it serves. On some networks that
question takes many seconds, and the workbench then looks as if it had failed to start."""
import http.server
import socket
import socketserver


class ThreadingHTTPServer(http.server.ThreadingHTTPServer):
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    @classmethod
    def from_listener(cls, listener, handler):
        address = listener.getsockname()
        if (listener.family != socket.AF_INET or address[0] != '127.0.0.1'
                or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)):
            raise ValueError('expected a prebound IPv4 loopback listener')
        server = cls(address, handler, bind_and_activate=False)
        server.socket.close()
        server.socket = listener
        server.server_name, server.server_port = address
        return server

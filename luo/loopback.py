"""The standard server, without its reverse DNS lookup.

HTTPServer asks for the host name of its own address before it serves. On some networks that
question takes many seconds, and the workbench then looks as if it had failed to start."""
import http.server
import socketserver


class ThreadingHTTPServer(http.server.ThreadingHTTPServer):
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

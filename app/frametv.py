"""The Samsung Frame's own network service for Art Mode, as FrameDrive uses it.

Shared by the root helper (framedrive-usb), which only asks the TV what it
holds, and the live pictures (framedrive-live), which also load, show and
delete pictures. Standard library only.
"""

import base64
import json
import os
import random
import socket
import ssl
import struct
import time
import urllib.request
import uuid

TV_PORT = 8001  # Samsung's unencrypted port: its Art Mode channel asks for no pairing there


class TVError(Exception):
    """The TV's network service did not do what was asked."""


class ArtChannel:
    """The TV's own network service for Art Mode (Samsung's "art-app" channel):
    a WebSocket carrying JSON requests and replies. Written against the
    standard library so the Pi needs nothing installed for it."""

    def __init__(self, host, timeout=6):
        self.sock = socket.create_connection((host, TV_PORT), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        name = base64.b64encode(b"FrameDrive").decode()
        self.sock.sendall((
            f"GET /api/v2/channels/com.samsung.art-app?name={name} HTTP/1.1\r\n"
            f"Host: {host}:{TV_PORT}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.buffer = b""
        head = self._until(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise TVError("the TV refused the connection")
        deadline = time.monotonic() + timeout
        while self._message(deadline).get("event") != "ms.channel.ready":
            pass

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def _until(self, marker):
        while marker not in self.buffer:
            self._more()
        head, self.buffer = self.buffer.split(marker, 1)
        return head

    def _more(self):
        chunk = self.sock.recv(65536)
        if not chunk:
            raise TVError("the TV closed the connection")
        self.buffer += chunk

    def _take(self, count):
        while len(self.buffer) < count:
            self._more()
        taken, self.buffer = self.buffer[:count], self.buffer[count:]
        return taken

    def _frame(self, opcode, payload):
        mask = os.urandom(4)
        size = len(payload)
        if size < 126:
            head = bytes([0x80 | opcode, 0x80 | size])
        elif size < 65536:
            head = bytes([0x80 | opcode, 0x80 | 126]) + struct.pack(">H", size)
        else:
            head = bytes([0x80 | opcode, 0x80 | 127]) + struct.pack(">Q", size)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def _message(self, deadline):
        """The next JSON message from the TV."""
        text = b""
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TVError("the TV did not answer in time")
            self.sock.settimeout(remaining)
            try:
                first, second = self._take(2)
                size = second & 0x7F
                if size == 126:
                    size = struct.unpack(">H", self._take(2))[0]
                elif size == 127:
                    size = struct.unpack(">Q", self._take(8))[0]
                if size > 32 * 1024 * 1024:
                    raise TVError("the TV sent something enormous")
                mask = self._take(4) if second & 0x80 else None
                payload = self._take(size)
            except socket.timeout:
                raise TVError("the TV did not answer in time") from None
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            opcode = first & 0x0F
            if opcode == 0x9:  # ping
                self._frame(0xA, payload)
            elif opcode == 0x8:
                raise TVError("the TV closed the connection")
            elif opcode in (0x0, 0x1):
                text += payload
                if first & 0x80:  # last piece of the message
                    try:
                        return json.loads(text)
                    except ValueError:
                        raise TVError("the TV sent something unreadable") from None

    def ask(self, request, timeout=8, **fields):
        """Send one request; return the TV's reply to it as a dict."""
        ident = str(uuid.uuid4())
        body = {"request": request, "id": ident, "request_id": ident, **fields}
        self._frame(0x1, json.dumps({"method": "ms.channel.emit", "params": {
            "event": "art_app_request", "to": "host", "data": json.dumps(body)}}).encode())
        deadline = time.monotonic() + timeout
        while True:
            message = self._message(deadline)
            if message.get("event") != "d2d_service_message":
                continue
            try:
                reply = json.loads(message.get("data"))
            except (TypeError, ValueError):
                continue
            if reply.get("request_id") == ident or reply.get("id") == ident:
                if reply.get("event") == "error":
                    raise TVError(f"the TV answered with error {reply.get('error_code')}")
                return reply

    def photos(self):
        """Every picture the TV holds: a list of dicts."""
        reply = self.ask("get_content_list", category="MY-C0002", timeout=15)
        try:
            return json.loads(reply["content_list"])
        except (KeyError, TypeError, ValueError):
            raise TVError("the TV's list of pictures was unreadable") from None


    def art_mode(self):
        """True while the TV is showing Art Mode."""
        return self.ask("get_artmode_status").get("value") == "on"

    def to_art_mode(self):
        """Switch the TV into Art Mode, whatever input it is showing."""
        self.ask("set_artmode_status", value="on")

    def current(self):
        """The picture Art Mode has selected: a dict with content_id and category_id."""
        return self.ask("get_current_artwork")

    def show(self, content_id, category_id=None):
        """Switch Art Mode to a picture the TV holds."""
        self.ask("select_image", category_id=category_id or MY_PHOTOS, content_id=content_id, show=True)

    def delete(self, content_ids):
        """Remove pictures from the TV."""
        self.ask("delete_image_list", timeout=30,
                 content_id_list=[{"content_id": content_id} for content_id in content_ids])

    def _wait(self, event, timeout):
        deadline = time.monotonic() + timeout
        while True:
            message = self._message(deadline)
            if message.get("event") != "d2d_service_message":
                continue
            try:
                reply = json.loads(message.get("data"))
            except (TypeError, ValueError):
                continue
            if reply.get("event") == "error":
                raise TVError(f"the TV answered with error {reply.get('error_code')}")
            if reply.get("event") == event:
                return reply

    def load(self, data, file_type="jpg"):
        """Save a picture (the bytes of a JPEG or PNG) into My Photos, with no
        mat. Returns the id the TV gave it. The TV names a second connection to
        send the file over, and says when it has stored it."""
        ident = str(uuid.uuid4())
        body = {
            "request": "send_image", "file_type": file_type, "id": ident, "request_id": ident,
            "conn_info": {"d2d_mode": "socket", "connection_id": random.randrange(4 * 1024 ** 3), "id": ident},
            "image_date": time.strftime("%Y:%m:%d %H:%M:%S"),
            "matte_id": "none", "portrait_matte_id": "none", "file_size": len(data),
        }
        self._frame(0x1, json.dumps({"method": "ms.channel.emit", "params": {
            "event": "art_app_request", "to": "host", "data": json.dumps(body)}}).encode())
        try:
            where = json.loads(self._wait("ready_to_use", 15)["conn_info"])
            link = self._second_link(where)
        except (KeyError, TypeError, ValueError):
            raise TVError("the TV did not say where to send the picture") from None
        try:
            head = json.dumps({"num": 0, "total": 1, "fileLength": len(data), "fileName": "framedrive",
                               "fileType": file_type, "secKey": where["key"], "version": "0.0.1"}).encode()
            link.sendall(len(head).to_bytes(4, "big") + head + data)
            content_id = self._wait("image_added", 40).get("content_id")
        finally:
            link.close()
        if not content_id:
            raise TVError("the TV did not name the picture it stored")
        return content_id

    def _second_link(self, where):
        """The extra connection the TV names for sending or fetching files."""
        link = socket.create_connection((where["ip"], int(where["port"])), timeout=30)
        if where.get("secured"):
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # the TV's own certificate, on the home network
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            link = context.wrap_socket(link)
        return link

    def thumbnails(self, content_ids):
        """Small previews of pictures the TV holds: {content_id: JPEG bytes}.
        The TV leaves out the ones it has no preview for."""
        ident = str(uuid.uuid4())
        reply = self.ask("get_thumbnail_list", timeout=20,
                         content_id_list=[{"content_id": content_id} for content_id in content_ids],
                         conn_info={"d2d_mode": "socket", "connection_id": random.randrange(4 * 1024 ** 3),
                                    "id": ident})
        try:
            link = self._second_link(json.loads(reply["conn_info"]))
        except (KeyError, TypeError, ValueError):
            raise TVError("the TV did not say where to fetch the previews") from None

        def take(count):
            data = b""
            while len(data) < count:
                chunk = link.recv(count - len(data))
                if not chunk:
                    raise EOFError
                data += chunk
            return data

        found = {}
        try:
            total, done = 1, 0
            while done < total:
                head = json.loads(take(int.from_bytes(take(4), "big")))
                data = take(int(head["fileLength"]))
                total, done = int(head["total"]), int(head["num"]) + 1
                # fileName ends "..._small_<content id>_<n>.jpg"
                for content_id in content_ids:
                    if f"_{content_id}_" in head.get("fileName", "") or head.get("fileID") == content_id:
                        found[content_id] = data
        except (EOFError, OSError, ValueError, KeyError):
            pass  # what arrived is still good
        finally:
            link.close()
        return found

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def tv_power_state(host, timeout=4):
    """"on", "standby", ... from the TV's public information page."""
    with urllib.request.urlopen(f"http://{host}:{TV_PORT}/api/v2/", timeout=timeout) as reply:
        return json.load(reply).get("device", {}).get("PowerState", "")


MY_PHOTOS = "MY-C0002"  # the TV's name for its "My Photos" collection

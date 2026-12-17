import email
import email.policy
import socketserver
import threading

from django.urls import reverse

from vote.models import Choice, Poll, Token


class FakeSMTPServer(socketserver.ThreadingTCPServer):
    """A minimal SMTP server on a free local port that records what it receives.

    It speaks just enough SMTP for smtplib: no TLS and no authentication. Recipients
    listed in ``rejected`` get a 550 on RCPT TO, as a real server answers an unknown
    mailbox.
    """

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakeSMTPHandler)
        self.messages = []
        self.rejected = set()
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)

    @property
    def port(self):
        return self.server_address[1]

    def start(self):
        self.thread.start()

    def stop(self):
        self.shutdown()
        self.server_close()


class FakeSMTPHandler(socketserver.StreamRequestHandler):
    def reply(self, line):
        self.wfile.write(line.encode() + b"\r\n")

    def handle(self):
        self.reply("220 fake ESMTP")
        sender, recipients = None, []
        while line := self.rfile.readline():
            command = line.decode("ascii", "replace").strip()
            verb = command.split(" ", 1)[0].upper()
            if verb in ("EHLO", "HELO"):
                self.reply("250 fake")
            elif verb == "MAIL":
                sender, recipients = command.split(":", 1)[1].strip().strip("<>"), []
                self.reply("250 OK")
            elif verb == "RCPT":
                recipient = command.split(":", 1)[1].strip().strip("<>")
                if recipient in self.server.rejected:
                    self.reply("550 No such user here")
                else:
                    recipients.append(recipient)
                    self.reply("250 OK")
            elif verb == "DATA":
                self.reply("354 End data with <CR><LF>.<CR><LF>")
                data = []
                while (line := self.rfile.readline()) not in (b".\r\n", b""):
                    data.append(line[1:] if line.startswith(b"..") else line)
                self.server.messages.append(
                    {
                        "from": sender,
                        "to": recipients,
                        "message": email.message_from_bytes(
                            b"".join(data), policy=email.policy.default
                        ),
                    }
                )
                self.reply("250 OK")
            elif verb == "RSET":
                sender, recipients = None, []
                self.reply("250 OK")
            elif verb == "NOOP":
                self.reply("250 OK")
            elif verb == "QUIT":
                self.reply("221 Bye")
                return
            else:
                self.reply("502 Command not implemented")


def make_poll(type="simple_choice", choices=("A", "B", "C"), voters=2, **fields):
    fields.setdefault("title", "Poll")
    poll = Poll.objects.create(type=type, question_text="Question?", num_tokens=voters, **fields)
    for text in choices:
        Choice.objects.create(poll=poll, choice_text=text)
    tokens = [Token.objects.create(poll=poll) for _ in range(voters)]
    return poll, tokens


def url(name, poll):
    return reverse("vote:polls:" + name, args=(poll.identifier,))

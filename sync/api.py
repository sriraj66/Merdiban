"""Master HTTP API used by counters. Auth: X-Terminal-Code + X-Terminal-Secret headers."""
from rest_framework.response import Response
from rest_framework.views import APIView

from .master import apply_docs, authenticate, build_pull


class TerminalAPIView(APIView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        self.terminal = authenticate(request.headers.get("X-Terminal-Code", ""),
                                     request.headers.get("X-Terminal-Secret", ""))

    def denied(self):
        return Response({"error": "unknown counter or wrong secret"}, status=401)


class PushView(TerminalAPIView):
    def post(self, request):
        if not self.terminal:
            return self.denied()
        docs = request.data.get("docs") or []
        return Response({"results": apply_docs(self.terminal, docs)})


class PullView(TerminalAPIView):
    def get(self, request):
        if not self.terminal:
            return self.denied()
        try:
            since = int(request.query_params.get("since", 0))
        except ValueError:
            since = 0
        return Response(build_pull(self.terminal, since))


class PingView(TerminalAPIView):
    def get(self, request):
        if not self.terminal:
            return self.denied()
        return Response({"ok": True, "terminal": self.terminal.code})

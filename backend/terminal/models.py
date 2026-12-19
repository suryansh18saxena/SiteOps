import json

from django.conf import settings
from django.db import models
from django.utils import timezone

from accounts.tenancy import WorkspaceScopedQuerySet


class TerminalSessionQuerySet(WorkspaceScopedQuerySet):
    workspace_field = "workspace"


class TerminalSession(models.Model):
    """One emergency raw-terminal session, recorded for audit.

    Output is stored as ``TerminalRecordingChunk`` rows (one per chunk the agent
    sent), written through ``append_output``; read it back with ``events`` /
    ``transcript``. ``recording`` only holds sessions recorded by older versions.
    """

    # Recordings are an audit trail: they outlive the server (server becomes NULL,
    # server_name keeps the record readable).
    server = models.ForeignKey(
        "servers.Server", on_delete=models.SET_NULL, null=True, blank=True, related_name="terminal_sessions"
    )
    server_name = models.CharField(max_length=100, blank=True, default="")
    # The workspace of the server at the time (kept when the server is removed, like
    # server_name). Set in save() from the server if omitted.
    workspace = models.ForeignKey(
        "accounts.Workspace", on_delete=models.SET_NULL, null=True, blank=True, related_name="terminal_sessions"
    )
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="terminal_sessions"
    )
    # The id shared with the agent; also the suffix of the channel group
    # ``terminal_<session_id>`` (see CONTRACTS.md).
    session_id = models.CharField(max_length=80, unique=True)
    opened_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)
    recording = models.TextField(blank=True, default="")

    objects = TerminalSessionQuerySet.as_manager()

    class Meta:
        ordering = ["-opened_at"]

    def __str__(self) -> str:
        return f"terminal {self.session_id} on {self.server_id}"

    def save(self, *args, **kwargs):
        if self.workspace_id is None and self.server_id is not None:
            self.workspace_id = self.server.workspace_id
        super().save(*args, **kwargs)

    def append_output(self, data: str) -> None:
        """Append one chunk of PTY output to the recording (one cheap INSERT)."""
        offset = round((timezone.now() - self.opened_at).total_seconds(), 3)
        TerminalRecordingChunk.objects.create(session=self, t=offset, data=data)

    @property
    def events(self) -> list[dict]:
        """``[{"t": seconds, "data": output}]`` in arrival order.

        Sessions recorded before chunks existed kept JSON Lines in ``recording``.
        """
        legacy = [json.loads(line) for line in self.recording.splitlines() if line]
        chunks = [{"t": t, "data": data} for t, data in self.chunks.values_list("t", "data")]
        return legacy + chunks

    @property
    def transcript(self) -> str:
        """The raw PTY output, concatenated."""
        return "".join(event["data"] for event in self.events)


class TerminalRecordingChunk(models.Model):
    """One chunk of a session's PTY output. Append-only; ordered by id."""

    session = models.ForeignKey(TerminalSession, on_delete=models.CASCADE, related_name="chunks")
    t = models.FloatField(help_text="Seconds since the session opened.")
    data = models.TextField()

    class Meta:
        ordering = ["id"]

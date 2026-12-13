"""Feed synthetic, already selected scopes into the offline pipeline and benchmark."""
import run


def fixture_init(base, snapshot, *args, **kwargs):
    return run._initialize(base, lambda history, sources: snapshot.read_bytes(), *args, **kwargs)

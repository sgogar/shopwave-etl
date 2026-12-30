"""Two interchangeable stores: Cloud Storage in GCP, a plain folder for local tests."""
import hashlib
from pathlib import Path


class GcsStorage:
    def __init__(self, client=None):
        from google.cloud import storage
        self._client = client or storage.Client()

    def read(self, bucket, name):
        """Return (content, generation), or None if the object no longer exists."""
        blob = self._client.bucket(bucket).get_blob(name)
        if blob is None:
            return None
        # Pin the generation so content and generation always belong together.
        return blob.download_as_bytes(if_generation_match=blob.generation), str(blob.generation)

    def write(self, bucket, name, content, content_type="text/csv"):
        self._client.bucket(bucket).blob(name).upload_from_string(content, content_type=content_type)

    def delete(self, bucket, name):
        blob = self._client.bucket(bucket).get_blob(name)
        if blob is not None:
            blob.delete()

    def list(self, bucket, prefix):
        """Return {name: generation}."""
        return {b.name: str(b.generation) for b in self._client.list_blobs(bucket, prefix=prefix)}


class LocalStorage:
    """Each bucket is a folder under root. The generation is a content hash."""

    def __init__(self, root):
        self._root = Path(root)

    def _path(self, bucket, name):
        return self._root / bucket / name

    @staticmethod
    def _generation(content):
        return hashlib.md5(content).hexdigest()

    def read(self, bucket, name):
        path = self._path(bucket, name)
        if not path.is_file():
            return None
        content = path.read_bytes()
        return content, self._generation(content)

    def write(self, bucket, name, content, content_type="text/csv"):
        path = self._path(bucket, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())

    def delete(self, bucket, name):
        self._path(bucket, name).unlink(missing_ok=True)

    def list(self, bucket, prefix):
        base = self._root / bucket
        names = (p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file())
        return {n: self._generation(self._path(bucket, n).read_bytes()) for n in sorted(names) if n.startswith(prefix)}

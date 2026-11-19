"""Blue Economy Assistant (the local-rag program): ask questions about your own files with a model that runs on your computer."""
from .collection import Collection, CollectionError
from .models import ModelError, Models
from .sql import SQLError

__all__ = ["Collection", "CollectionError", "ModelError", "Models", "SQLError"]

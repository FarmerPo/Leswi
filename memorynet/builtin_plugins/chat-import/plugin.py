"""Install the local source adapters as a built-in capability."""
from memorynet import chat_sources


def create(context):
    return chat_sources

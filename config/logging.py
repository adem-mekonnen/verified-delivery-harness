import logging, sys

def setup():
    # stderr only: stdout belongs to the MCP stdio transport
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

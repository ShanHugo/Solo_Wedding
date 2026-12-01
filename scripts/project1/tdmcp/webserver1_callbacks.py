"""
Web Server DAT Callbacks for MCP Server

Routes HTTP requests to the MCPServerExt extension.
Assign this DAT as the 'callbacks' parameter on the Web Server DAT.
"""


def onHTTPRequest(webServerDAT, request, response):
	ext = webServerDAT.parent().ext.MCPServerExt
	return ext.HandleHTTPRequest(request, response)


def onServerStart(webServerDAT):
	# The one textport line a working server prints (MCPServerExt._say).
	webServerDAT.parent().ext.MCPServerExt.ServerListening(webServerDAT.par.port.eval())
	return


def onServerStop(webServerDAT):
	webServerDAT.parent().ext.MCPServerExt._say("Web server stopped")
	return


# ─────────────────────────────────────────────────────────────────
# WebSocket stubs (required by Web Server DAT but unused)
# ─────────────────────────────────────────────────────────────────

def onWebSocketOpen(webServerDAT, client, uri):
	return

def onWebSocketClose(webServerDAT, client):
	return

def onWebSocketReceiveText(webServerDAT, client, data):
	return

def onWebSocketReceiveBinary(webServerDAT, client, data):
	return

def onWebSocketReceivePing(webServerDAT, client, data):
	return

def onWebSocketReceivePong(webServerDAT, client, data):
	return

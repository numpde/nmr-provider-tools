# SDK 0.16.1

Pinned source acquisition now preserves the HTTPS origin's `Host` header while routing through the explicitly selected proxy. Previously, routing changed urllib's request host before it generated that header, so GitHub received the proxy address and repeatedly redirected the download. The initial request and each redirect now retain their own origin authority. Ambient proxy settings and `NO_PROXY` cannot bypass the selected route.

The existing route regression now inspects the actual headers passed to urllib's HTTPS connection as well as the CONNECT destination. Redirect checks also require the new origin header after each cross-origin redirect. Source admission, exact archive hashes, replacement and route retirement remain with their existing owners.

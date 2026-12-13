"""Additive homelab map: topology, discovery, racks, docs, optional MCP.

This package never writes ``fleet.json`` or the history database. Fleet peers
stay in the existing registry. Discovered facts attach by MAC, IP or hostname
and do not rename or delete a protected device.
"""

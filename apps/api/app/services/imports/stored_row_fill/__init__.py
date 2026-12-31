"""Fill stored rows that would get a product now (BACKLOG-347).

A new import is matched by the one product matcher (D-068). Rows stored before a product, a link or a
rule existed were never matched again. This package shows per importer which of those rows would get a
product today, lets a person pick codes, fills them in one step and can take that step back.

- ``base``: what every importer shares: picking, the figures of before and after, one step, undo;
- ``sell_through``, ``shipments``, ``distributor_sales``, ``line_ups``: how one importer finds its open
  rows and how it stores a product, always through that importer's own matcher and its own apply.

Rows that have a product and would get another one today are a list of their own (``other_products``).
Nothing here changes them.
"""

---
name: DataTable
package: "@bank/ui"
version: "4.0.0"
category: "data-display"
description: "Sortable, paginated data table with virtualization."
props:
  - name: columns
    type: "ColumnDef[]"
    required: true
  - name: rows
    type: "Row[]"
    required: true
  - name: pageSize
    type: number
    required: false
    default: 25
---

# DataTable

Replaces JSP `<c:forEach>` rendering of `<table>` elements.

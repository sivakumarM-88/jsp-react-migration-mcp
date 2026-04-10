---
name: Button
package: "@bank/ui"
version: "4.0.0"
category: "input"
description: "Primary action button with bank-standard sizing and a11y."
props:
  - name: variant
    type: "'primary' | 'secondary' | 'danger'"
    required: false
    default: "primary"
    description: "Visual style of the button"
  - name: onClick
    type: "() => void"
    required: true
    description: "Handler invoked when the user clicks the button"
  - name: disabled
    type: boolean
    required: false
    default: false
---

# Button

The standard bank Button. Use for any user-initiated action.

## Accessibility

- Always include a clear text label.
- The component renders a real `<button>` element with role="button".

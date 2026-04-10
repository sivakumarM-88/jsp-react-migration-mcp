import { Button } from "@bank/ui";

export function SaveButton({ onSave }: { onSave: () => void }) {
  return <Button variant="primary" onClick={onSave}>Save</Button>;
}

import { DataTable } from "@bank/ui";

export function AccountsTable({ rows }: { rows: Array<{ id: string; balance: number }> }) {
  return (
    <DataTable
      columns={[{ key: "id", header: "Account" }, { key: "balance", header: "Balance" }]}
      rows={rows}
    />
  );
}

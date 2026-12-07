import React from "react";
import { useOrders } from "../api";

export class OrderListBase extends React.Component {}

export function OrderList({ customerId }: { customerId: number }) {
  const { data } = useOrders(customerId);
  return <ul>{(data ?? []).map((o: any) => <li key={o.id}>{o.total}</li>)}</ul>;
}

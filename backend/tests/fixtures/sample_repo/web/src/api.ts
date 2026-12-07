import { useQuery } from "@tanstack/react-query";

/** Fetch orders for a customer. */
export async function fetchOrders(customerId: number) {
  const res = await fetch(`/orders?customer=${customerId}`);
  return res.json();
}

export const useOrders = (customerId: number) =>
  useQuery({ queryKey: ["orders", customerId], queryFn: () => fetchOrders(customerId) });

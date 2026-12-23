interface Page<T> {
  items: T[];
  next_after: string | null;
}

/** Read a cursor-paginated catalog for controls that need every selectable resource. */
export async function collectPages<T>(load: (after?: string) => Promise<Page<T>>): Promise<T[]> {
  const items: T[] = [];
  const seen = new Set<string>();
  let after: string | undefined;
  do {
    const page = await load(after);
    items.push(...page.items);
    after = page.next_after ?? undefined;
    if (after) {
      if (seen.has(after)) throw new Error("The resource list returned a repeated pagination cursor");
      seen.add(after);
    }
  } while (after);
  return items;
}

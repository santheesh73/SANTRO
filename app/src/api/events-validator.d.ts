import type { SantroEvent } from "./events";

declare const isSantroEvent: (value: unknown) => value is SantroEvent;
export default isSantroEvent;

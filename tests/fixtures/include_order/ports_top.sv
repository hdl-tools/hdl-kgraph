// #443: a port-list fragment header that sorts before its includer.
module top(
`include "ports.svh"
);
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule

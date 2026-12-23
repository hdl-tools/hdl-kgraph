// #443: a port-list fragment header that sorts after its includer.
module top(
`include "zports.svh"
);
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule

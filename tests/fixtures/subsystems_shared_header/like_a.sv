module sub (input logic a);
endmodule

module top (input logic a);
  `include "shared_w.svh"
  sub v (.a(a));
endmodule

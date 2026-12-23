module sub(input logic a);
endmodule
module top(input logic a); // `define USE_W
  initial $display("`define USE_W"); /* `define USE_W */
  wire \a`b ; /* `include "body.svh" */ // `include "body.svh"
  initial $display("`include \"body.svh\""); wire \`undef ;
`ifdef USE_W
  sub w (.a(a));
`else
  sub u (.a(a));
`endif
endmodule

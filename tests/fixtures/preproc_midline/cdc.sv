module leaf(input logic ca, input logic cb, input logic d, output logic q);
  logic s; `define DIRECT
  always_ff @(posedge ca) s <= d;
`ifdef DIRECT
  always_ff @(posedge cb) q <= s;
`else
  logic m;
  always_ff @(posedge cb) begin m <= s; q <= m; end
`endif
endmodule
module top(input logic ca, input logic cb, input logic d, output logic [1:0] q); `include "cdc_body.svh" leaf v (.ca(ca), .cb(cb), .d(d), .q(q[1]));
endmodule

// Two copies of leaf with swapped clocks.
module leaf(input logic ck, d, output logic q);
  logic div, r;
  always_ff @(posedge ck) div <= ~div;
  always_ff @(posedge div) r <= d;
  always_ff @(posedge ck) q <= r;
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  leaf p (.ck(ca), .d(d[0]), .q(q[0]));
  leaf v (.ck(cb), .d(d[1]), .q(q[1]));
endmodule

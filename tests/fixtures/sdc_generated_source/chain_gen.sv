// #413: the leaf of chain.sv as an instance array and in a generate block.
module hleaf(input logic ca, cb, d, output logic q);
  logic div, div2, a_q, s1;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) div2 <= ~div2;
  always_ff @(posedge div2) a_q <= d;
  always_ff @(posedge cb) begin
    s1 <= a_q;
    q <= s1;
  end
endmodule
module top(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
  hleaf u [1:0] (.ca(ca), .cb(cb), .d(d[1:0]), .q(q[1:0]));
  if (1) begin : g
    hleaf u (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]));
  end
endmodule

// #521: no p in the top level; one in each element of a loop, one in an array.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module other(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module wrap(input logic ca, cb, d, output logic q);
  leaf p (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module wrap2(input logic ca, cb, d, output logic q);
  other p (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top(input logic ca, cb, d, output logic [3:0] q);
  for (genvar i = 0; i < 2; i++) begin : g
    wrap w (.ca(ca), .cb(cb), .d(d), .q(q[i]));
  end
  wrap2 v [1:0] (.ca(ca), .cb(cb), .d(d), .q(q[3:2]));
endmodule

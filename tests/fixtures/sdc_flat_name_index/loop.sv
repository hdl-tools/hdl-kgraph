// A loop of more than ten iterations: [12] is an index, not the class of 1 and 2.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module mid(input logic ca, cb, input logic [12:0] d, output logic [12:0] q);
  for (genvar i = 0; i < 13; i++) begin : g
    leaf u (.ca(ca), .cb(cb), .d(d[i]), .q(q[i]));
  end
endmodule
module top(input logic ca, cb, input logic [12:0] d, output logic [12:0] q);
  mid m (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule

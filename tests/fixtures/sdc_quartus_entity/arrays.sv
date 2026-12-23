// #478: the entity:instance name of an instance array and in a generate loop.
module leaf(input logic ca, cb, d, output logic q);
  logic l_q;
  always_ff @(posedge ca) l_q <= d;
  always_ff @(posedge cb) q <= l_q;
endmodule
module other(input logic ca, cb, d, output logic q);
  logic a, s;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) s <= a;
  assign q = s;
endmodule
module loop(input logic ca, cb, d, output logic [3:0] q);
  for (genvar i = 0; i < 2; i++) begin : g
    leaf s_reg (.ca(ca), .cb(cb), .d(d), .q(q[2*i]));
    other leaf (.ca(ca), .cb(cb), .d(d), .q(q[2*i+1]));
  end
endmodule
module arr(input logic ca, cb, d, output logic [2:0] q);
  leaf s_reg [1:0] (.ca(ca), .cb(cb), .d(d), .q(q[1:0]));
  other leaf (.ca(ca), .cb(cb), .d(d), .q(q[2]));
endmodule
module top(input logic ca, cb, d, output logic [6:0] q);
  loop lp (.ca(ca), .cb(cb), .d(d), .q(q[3:0]));
  arr ar (.ca(ca), .cb(cb), .d(d), .q(q[6:4]));
endmodule

// #429: the pin's net reaches the flops through bit selects bound to the
// ports of a submodule (.d(d[i])), in two copies of mid.
module sync(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module mid(input logic cb, input logic [1:0] d, output logic [1:0] q);
  for (genvar i = 0; i < 2; i++) begin : g
    sync s (.cb(cb), .d(d[i]), .q(q[i]));
  end
endmodule

module top(input logic ca, cb, input logic [1:0] di, output logic [1:0] q0, q1);
  logic [1:0] x;
  always_ff @(posedge ca) x <= di;
  mid u (.cb(cb), .d(x), .q(q0));
  mid v (.cb(cb), .d(x), .q(q1));
endmodule

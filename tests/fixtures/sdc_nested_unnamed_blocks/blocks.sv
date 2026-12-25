// #690: a named generate block in an unnamed `begin` / `end` that holds nothing
// else, around a net and around an instance.
module nleaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module nmid(input logic ca, cb, d, output logic q);
  if (1) begin
    if (1) begin : gg
      logic a_q;
      always_ff @(posedge ca) a_q <= d;
      always_ff @(posedge cb) q <= a_q;
    end
  end
endmodule
module top(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
  nmid u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  if (1) begin
    if (1) begin : hh
      nleaf v (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
    end
  end
  if (0) begin : no
  end else if (1) begin : yes
    nleaf w (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]));
  end
endmodule

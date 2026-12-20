// #324: the capturing flop is in a sub-module and drives its output port so.
module sub(input logic cb, i, output logic so);
  always_ff @(posedge cb) so <= i;
endmodule

module htop(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  sub u(.cb(cb), .i(a_q), .so(q));
endmodule

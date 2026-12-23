// #429, the mirror of comb.sv: q_reg in u launches on ca, and an inverter
// sits between the output pin u/q and the capturing q0_reg (cb).
module leaf(input logic ca, d, output logic q);
  always_ff @(posedge ca) q <= d;
endmodule

module top(input logic ca, cb, d0, output logic q0);
  logic y, t;
  leaf u (.ca(ca), .d(d0), .q(y));
  assign t = ~y;
  always_ff @(posedge cb) q0 <= t;
endmodule

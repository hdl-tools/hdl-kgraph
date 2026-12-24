// #479: an SV top M over a VHDL vmid (mixed.vhd), whose instance u is of the
// SV smid: M/u/L crosses languages twice.
// a_q -> q (through m) is an unsynchronized ca -> cb crossing; sel ties it off.
module leaf(input logic ca, cb, d, s, output logic q);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
endmodule
module smid(input logic ca, cb, d, s);
  leaf L (.ca(ca), .cb(cb), .d(d), .s(s), .q());
  leaf K (.ca(ca), .cb(cb), .d(d), .s(s), .q());
endmodule
module top(input logic ca, cb, d, s);
  vmid M (.ca(ca), .cb(cb), .d(d), .s(s));
endmodule

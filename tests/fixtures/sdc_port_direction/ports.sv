// #342: qb_reg captures a_q (an unsynchronized ca -> cb crossing) and drives
// the output port qb; y captures qb back on ca (a crossing launched from the
// flop that drives qb). d is an input port, po a_q's own output port.
module top(input logic ca, cb, d, output logic qb, po, y);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) qb <= a_q;
  always_ff @(posedge ca) y <= qb;
  assign po = a_q;
endmodule

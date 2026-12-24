// `a_q` is launched by ca, resets the flop `z` and is read as data behind logic
// by the flop `q` on cb (#641). The tests replace the line of `c`.
module buff(input logic i, output logic o);
  assign o = i;
endmodule

module top(input logic ca, cb, d, e, output logic q, z, y);
  logic a_q, b_q, c, m, r2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) b_q <= e;
  always_ff @(posedge ca or negedge a_q) if (!a_q) z <= 0; else z <= e;
  assign c = a_q & e;
  always_ff @(posedge cb) q <= c;
endmodule

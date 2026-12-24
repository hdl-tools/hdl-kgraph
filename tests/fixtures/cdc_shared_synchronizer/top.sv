// One synchronizer cell, right in u1 and with logic in front of it in u2 (#656).
module sync2(input logic ck, d, output logic q);
  logic m;
  always_ff @(posedge ck) begin m <= d; q <= m; end
endmodule

// One flop: a synchronizer only with a second one behind it.
module sync1(input logic ck, d, output logic q);
  always_ff @(posedge ck) q <= d;
endmodule

module mid(input logic ck, d, output logic q);
  sync2 s(.ck(ck), .d(d), .q(q));
endmodule

module top(input logic ca, cb, d, e, output logic y1, y2);
  logic a_q, b_q, w1, w2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) b_q <= e;
  sync2 u1(.ck(cb), .d(a_q), .q(w1));
  sync2 u2(.ck(cb), .d(b_q & e), .q(w2));
  always_ff @(posedge cb) y1 <= w1;
  assign y2 = w2;
endmodule

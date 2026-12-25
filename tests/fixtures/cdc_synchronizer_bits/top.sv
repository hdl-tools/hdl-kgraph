// Synchronizer cells that each drive one bit of a vector (#685): logic follows
// the first flop of `u`; `u2` has its second flop at the reader. `ok` drives `en[0]`
// with two flops, `u3` drives `en[1]` with one. The tests replace single lines.
module at(input logic ck, d, output logic q);
  (* ASYNC_REG = "TRUE" *) logic m;
  always_ff @(posedge ck) m <= d;
  assign q = m;
endmodule

module at2(input logic ck, d, output logic q);
  (* ASYNC_REG = "TRUE" *) logic m;
  always_ff @(posedge ck) m <= d;
  assign q = m;
endmodule

module two(input logic ck, d, output logic q);
  logic m, n;
  always_ff @(posedge ck) begin m <= d; n <= m; end
  assign q = n;
endmodule

module top(input logic ca, cb, pd, pe, output logic z, y, x);
  logic a, b, c, e, dd;
  logic [1:0] ov, en;
  always_ff @(posedge ca) a <= pd;
  always_ff @(posedge ca) b <= pd;
  always_ff @(posedge ca) c <= pd;
  always_ff @(posedge ca) e <= pd;
  always_ff @(posedge ca) dd <= pe;
  at u(.ck(cb), .d(a), .q(ov[0]));
  at2 u2(.ck(cb), .d(b), .q(ov[1]));
  always_ff @(posedge cb) z <= ov[0] & pe;
  always_ff @(posedge cb) y <= ov[1];
  two ok(.ck(cb), .d(c), .q(en[0]));
  at u3(.ck(cb), .d(e), .q(en[1]));
  always_ff @(posedge cb) if (en[1]) x <= dd;
endmodule

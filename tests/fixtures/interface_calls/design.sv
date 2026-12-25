module tx (bif.m b, input logic ca, x);
  always_ff @(posedge ca) b.put(x);
endmodule
module rx (bif.m b, input logic cb, output logic q, p);
  always_ff @(posedge cb) q <= b.get();
  always_ff @(posedge cb) p <= b.cb0.d;
endmodule
module leaf (input logic c, x);
  logic a_q;
  always_ff @(posedge c) a_q <= x;
  function logic f();
    return a_q;
  endfunction
endmodule
module mid (input logic c, x);
  leaf v (.*);
endmodule
module gone (nob b, input logic c, output logic q);
  always_ff @(posedge c) q <= b.d;
endmodule
module top (input logic ca, cb, x, output logic q, p, s, t, u, w, w2);
  logic m;
  bif i (.ck(cb));
  tx t0 (.b(i), .ca(ca), .x(x));
  rx r0 (.b(i), .cb(cb), .q(q), .p(p));
  leaf l (.c(ca), .x(x));
  always_ff @(posedge cb) s <= l.f();  // a function of a module
  mid y (.c(ca), .x(x));
  always_ff @(posedge cb) t <= y.v.f();  // not followed: a warning
  always_ff @(posedge ca) i.cb0.e <= x;
  always_ff @(posedge cb) u <= i.r;
  always @(i.cb0) w2 <= m;  // on the clock of the block
  always_ff @(posedge ca) m <= x;
  nob n (.ck(ca));
  gone g0 (.b(n), .c(cb), .q(w));  // no such interface: a warning
endmodule

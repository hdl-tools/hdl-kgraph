// Inverters on the way into a synchronizer (#606). The tests edit the line
// `sync u ...`: `a_q`, `b_q`, `v` and the gray code `g_q` are launched by ca.
module sync (input logic c, d, output logic q);
  logic m;
  always_ff @(posedge c) begin
    m <= d;
    q <= m;
  end
endmodule

module sync4 (input logic c, input logic [3:0] d, output logic [3:0] q);
  logic [3:0] m;
  always_ff @(posedge c) begin
    m <= d;
    q <= m;
  end
endmodule

module shift (input logic c, d, output logic q);
  logic [1:0] s;
  always_ff @(posedge c) s <= {s[0], d};
  assign q = s[1];
endmodule

module elems (input logic c, d, output logic q);
  logic [1:0] s;
  always_ff @(posedge c) begin
    s[0] <= d;
    s[1] <= s[0];
  end
  assign q = s[1];
endmodule

module rsync (input logic c, rn, output logic q);
  logic m;
  always_ff @(posedge c or negedge rn)
    if (!rn) begin
      m <= 1'b0;
      q <= 1'b0;
    end else begin
      m <= 1'b1;
      q <= m;
    end
endmodule

module INVX1 (input logic A, output logic Y);
  assign Y = ~A;
endmodule

module top (
    input logic ca, cb, d, e, load, input logic [3:0] x,
    output logic q, p, y, output logic [3:0] w);
  logic a_q, b_q, n;
  logic [3:0] v, g_q;
  always_ff @(posedge ca) begin
    a_q <= d;
    b_q <= e;
    v <= x;
    g_q <= x ^ (x >> 1);
  end
  sync u (.c(cb), .d(~a_q), .q(q));
endmodule

// Units that name nets of an interface through a port (#572).
interface bif (input logic ck, input logic rst_n);
  logic q, r, f;
  logic [3:0] w;
  modport drv (output q, w, output .x(r));
  modport mon (input q, w, ck, rst_n, input .x(r));
  always_ff @(posedge ck) f <= q;
endinterface

module src (input logic c, d, bif.drv b);
  always_ff @(posedge c) begin
    b.q <= d;
    b.x <= d;
    b.w <= {4{d}};
  end
endmodule

// A synchronizer, a bare flop, a bus and logic on the members.
module dst (input logic c, bif.mon b, output logic [3:0] o);
  logic m;
  logic [3:0] n;
  always_ff @(posedge c or negedge b.rst_n)
    if (!b.rst_n) begin
      m <= 1'b0;
      o <= '0;
    end else begin
      m <= b.q;
      o[0] <= m;
      o[1] <= b.x;
      n <= b.w;
      o[2] <= &n;
    end
endmodule

// Takes the clock of the interface; hands its port on.
module mid (input logic c, d, interface b, output logic [3:0] o, output logic p);
  dst u_dst (.c, .b(b), .o);
  always_ff @(posedge b.ck) p <= d;
endmodule

module top (input logic ca, cb, rst_n, d, output logic [3:0] o [3], output logic [3:0] p);
  logic e;
  always_ff @(posedge cb) e <= d;
  bif one (.ck(ca), .rst_n);
  bif two (.ck(cb), .rst_n);
  bif many [2] (.ck(ca), .rst_n);
  src s_one (.c(ca), .d, .b(one));
  src s_two (.c(cb), .d, .b(two.drv));
  src s_many (.c(ca), .d, .b(many[1]));
  mid m_one (.c(cb), .d(e), .b(one), .o(o[0]), .p(p[0]));
  mid m_two (.c(cb), .d(e), .b(two), .o(o[1]), .p(p[1]));
  mid m_many (.c(cb), .d(e), .b(many[1]), .o(o[2]), .p(p[2]));
  always_ff @(posedge cb) p[3] <= one.f;
endmodule

// A design whose units name nets of each other by their path (#571).
module pr (input logic c, d);
  logic q;
  logic [7:0] w;
  always_ff @(posedge c) begin
    q <= d;
    w <= {8{d}};
  end
endmodule

module sync2 (input logic c, d, output logic q);
  logic m;
  always_ff @(posedge c) begin
    m <= d;
    q <= m;
  end
endmodule

// Reads out of itself: a net of `top`, one of its generate block, one of a sibling.
module child (input logic c, output logic [2:0] r);
  always_ff @(posedge c) begin
    r[0] <= top.a_q;
    r[1] <= g[0].q;
    r[2] <= p1.q;
  end
endmodule

// Is written from outside.
module sink (input logic c, output logic r);
  logic x;
  always_ff @(posedge c) r <= x;
endmodule

interface bus_if (input logic c);
  logic q;
  modport src (output q);
endinterface

module top (input logic ca, cb, d, output logic [7:0] s, output logic [2:0] r);
  logic a_q;
  logic m;
  always_ff @(posedge ca) a_q <= d;

  pr p1 (.c(ca), .d(d));
  pr p2 (.c(cb), .d(d));
  bus_if bus (.c(ca));
  sink u_s (.c(cb), .r(s[0]));
  sync2 u_sync (.c(cb), .d(p1.q), .q(s[1]));

  for (genvar i = 0; i < 2; i++) begin : g
    logic q;
    always_ff @(posedge ca) q <= d;
    child u_c (.c(cb), .r(r));
  end

  always_ff @(posedge ca) begin
    u_s.x <= d;
    bus.src.q <= d;
  end
  always_ff @(posedge cb) begin
    m <= $root.top.p1.w[3];
    s[2] <= m;
    s[3] <= bus.q;
    s[4] <= p2.q;
  end
  always_ff @(posedge p1.c) s[5] <= p1.q;
endmodule

// Looks into the design: the synchronizer stays one, and says who reads it.
module mon (input logic c, x);
  int n;
  always @(posedge c) if (x) n <= n + 1;
endmodule

module tb (input logic ca, cb, d, output logic [7:0] s, output logic [2:0] r);
  top u_top (.*);
  int n;
  wire seen = u_top.u_sync.m;
  mon u_mon (.c(cb), .x(u_top.u_sync.m));
  mon u_wait (.c(u_top.p1.q), .x(seen));
  always @(posedge u_top.p1.w[0]) n <= n + 1;
  always @(posedge ca) if (u_top.u_sync.m !== u_top.a_q) n <= 0;
endmodule

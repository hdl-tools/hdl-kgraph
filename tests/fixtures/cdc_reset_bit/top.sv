// Flops reset by one bit of a register of ca (#622). The tests edit the line
// `always_ff @(posedge cb ...`; `u_bus` and `y` stay.
module ff (input logic cb, rst_n, d, output logic q);
  always_ff @(posedge cb or negedge rst_n) if (!rst_n) q <= 1'b0; else q <= d;
endmodule

// The reset is a bit of a port.
module ff_bus (input logic cb, input logic [1:0] rst_n, input logic d, output logic q);
  always_ff @(posedge cb or negedge rst_n[0]) if (!rst_n[0]) q <= 1'b0; else q <= d;
endmodule

// A reset synchronizer built as a vector.
module rst_sync (input logic cb, arst_n, output logic rst_no, output logic [1:0] s);
  always_ff @(posedge cb or negedge arst_n) if (!arst_n) s <= '0; else s <= {s[0], 1'b1};
  assign rst_no = s[1];
endmodule

module top (
    input logic ca, cb, d, e, arst_n, input logic [1:0] dv, input logic i,
    output logic q, p, y, z, output logic [1:0] qv);
  typedef struct packed {logic a; logic b;} pair_t;
  localparam int K = 0;
  logic a_q, n, m;
  logic [1:0] r_q, w, bus_q;
  pair_t s;
  always_ff @(posedge ca) begin
    a_q <= d;
    r_q <= dv;
    s <= dv;
    bus_q <= dv;
  end
  always_ff @(posedge cb or negedge r_q[0]) if (!r_q[0]) q <= 1'b0; else q <= d;
  ff u_bus (.cb(cb), .rst_n(bus_q[1]), .d(d), .q(y));
  ff_bus u_part (.cb(cb), .rst_n(bus_q), .d(d), .q(z));
endmodule

// Instances that `bind` adds to modules of this file (#578).
module mon (input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule

module sync (input logic c, d, output logic q);
  logic m;
  always_ff @(posedge c) begin
    m <= d;
    q <= m;
  end
endmodule

module core (input logic ca, cb, d, output logic seen);
  logic a_q, b_q, driven;
  logic [3:0] w;
  struct packed {logic x, y;} st;
  always_ff @(posedge ca) begin
    a_q <= d;
    w <= {4{d}};
    st.y <= d;
    seen <= driven;
  end
endmodule

module top (input logic ca, cb, d, output logic s);
  core i (.*, .seen(s));
endmodule

bind core mon u_bare (.c(cb), .d(a_q), .q());
bind core sync u_sync (.c(cb), .d(w[2]), .q());
bind core mon u_drive (cb, d, driven);
bind top.i mon u_member (.c(cb), .d(st.y), .q());
module checks;
  logic a_q, cb;
  bind core : top.i sync u_logic (.c(cb), .d(a_q & d), .q());
endmodule

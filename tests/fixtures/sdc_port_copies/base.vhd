-- #583: outs.sv in VHDL.
library ieee; use ieee.std_logic_1164.all;
entity dst is port (cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of dst is
begin
  process (cb) begin
    if rising_edge(cb) then q <= d; end if;
  end process;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, d1, d2 : in std_logic; x_o, y_o : buffer std_logic; q1, q2 : out std_logic);
end entity;
architecture rtl of top is
begin
  process (ca) begin
    if rising_edge(ca) then x_o <= d1; y_o <= d2; end if;
  end process;
  u : entity work.dst port map (cb => cb, d => x_o, q => q1);
  v : entity work.dst port map (cb => cb, d => y_o, q => q2);
end architecture;

-- An extended identifier with a slash: it is named as written.
library ieee; use ieee.std_logic_1164.all;
entity leaf is
  port(ca, cb, d : in std_logic; q : out std_logic);
end entity;
architecture rtl of leaf is
  signal a_q, b_q : std_logic;
begin
  process(ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  process(cb) begin if rising_edge(cb) then b_q <= a_q; end if; end process;
  q <= b_q;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity top is
  port(ca, cb : in std_logic; d : in std_logic_vector(1 downto 0);
       q : out std_logic_vector(1 downto 0));
end entity;
architecture rtl of top is
begin
  \m/u1\ : entity work.leaf port map(ca => ca, cb => cb, d => d(0), q => q(0));
  v : entity work.leaf port map(ca => ca, cb => cb, d => d(1), q => q(1));
end architecture;
